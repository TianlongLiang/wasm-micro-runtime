"""Optional propagation of memory observations through selected helper bodies."""

from ..compiler.path_mapping import source_position
from .compare import type_shape


def changes_pointee(unit, declared, owner, observed):
    """Check that a helper recovers the caller's type after a void pointer conversion."""
    if not declared:
        return False
    if declared["kind"] != observed.get("kind"):
        return True
    if declared["kind"] == "record":

        def definition(scope, typ):
            return source_position(scope, typ["record"].rsplit(":", 1)[0])

        if definition(unit, declared) != definition(owner, observed):
            return True
    # The same header can describe different layouts under different flags.
    return type_shape(dict(declared, const=False), unit) != type_shape(
        dict(observed, const=False), owner
    )


def _helper_calls(functions, unit, function, lookup):
    """Yield direct calls whose callee and parameter positions are known."""
    for call in function.get("memory_evidence", []):
        if call.get("kind") != "helper_call":
            continue
        owner, helper = lookup(functions, unit, call["function"])
        if not helper or (call["internal"] and owner["source"] != unit["source"]):
            continue
        arguments = call["arguments"]
        if len(arguments) == len(helper.get("params", [])):
            yield owner, helper, arguments


def _helper_reinterprets(functions, unit, function, index, declared, layout_checks, lookup):
    """Follow one wrapper pointer through every directly mapped helper argument."""

    def changes(owner, observed):
        if (
            declared.get("kind") == observed.get("kind") == "record"
            and unit.get("_command")
            and owner.get("_command")
        ):
            layout_checks.append(
                {"param": index, "caller_type": declared, "helper_type": observed, "unit": owner}
            )
            return False
        return changes_pointee(unit, declared, owner, observed)

    pending = [(unit, function, index)]
    seen = set()
    while pending:
        scope, caller, source = pending.pop()
        for owner, helper, arguments in _helper_calls(functions, scope, caller, lookup):
            # Evidence numbers parameters relative to the wrapper environment.
            # Slot -1 is ordinary data in a helper with no environment.
            for slot, argument in enumerate(arguments, start=-1):
                key = id(helper), slot
                if argument != source or key in seen:
                    continue
                seen.add(key)
                # The definition can see a different layout of a shared
                # header even when neither side contains an explicit cast.
                target = helper["params"][slot + 1].get("pointee", {})
                if (
                    owner is not unit
                    and declared.get("kind") == target.get("kind") == "record"
                    and changes(owner, target)
                ):
                    return True
                for item in helper.get("memory_evidence", []):
                    if (
                        item.get("param") == slot
                        and item.get("kind")
                        in ("record_cast", "typed_reinterpretation", "unresolved_cast")
                        and changes(owner, item.get("native_type", {}))
                    ):
                        return True
                pending.append((owner, helper, slot))
    return False


def helper_memory(functions, unit, function, lookup):
    """Transfer direct buffer checks and detect incompatible uses along helper chains."""
    evidence = []
    layout_checks = []
    for item in function.get("memory_evidence", []):
        if item.get("param") == -1:
            continue  # Execution environment when bound as a WAMR wrapper.
        if item.get("kind") in ("address_call", "address_consumption"):
            continue  # Helper summaries are not accesses to the wrapper pointee.
        if item.get("kind") == "record_cast":
            valid = True
            for call in item.get("helpers", []):
                owner, helper = lookup(functions, unit, call["function"])
                if not helper or (call["internal"] and owner["source"] != unit["source"]):
                    valid = False
                    break
                buffers = {
                    e["param"]
                    for e in helper.get("memory_evidence", [])
                    if e.get("kind") == "buffer" and not e.get("pointee_uses")
                }
                if not set(call["positions"]) <= buffers:
                    valid = False
                    break
            if not valid:
                unresolved = dict(item, kind="unresolved_cast", helper=call["function"])
                if helper:
                    locations = [
                        e["access_location"]
                        for e in helper.get("memory_evidence", [])
                        if e.get("access_location")
                    ]
                    if locations:
                        unresolved["access_location"] = locations[0]
                evidence.append(unresolved)
                continue
        evidence.append(item)
    # Integer address calls need the selected definition, which may live in
    # another translation unit. Summaries retain the same parameter numbering
    # as ordinary helper evidence, including variadic argument positions.
    pending = [(unit, function, None, None)]
    seen = set()
    while pending:
        scope, caller, source, wrapper_param = pending.pop()
        for call in caller.get("memory_evidence", []):
            if call.get("kind") != "address_call":
                continue
            if source is not None and call["param"] != source:
                continue
            origin = call["param"] if source is None else wrapper_param
            if source is None and (
                origin < 0
                or origin + 1 >= len(function.get("params", []))
                or function["params"][origin + 1].get("kind") != "pointer"
            ):
                continue
            owner, helper = lookup(functions, scope, call["function"])
            if not helper or (call["internal"] and owner["source"] != scope["source"]):
                continue
            key = id(helper), call["slot"], origin
            if key in seen:
                continue
            seen.add(key)
            if any(
                e.get("kind") == "address_consumption" and e.get("param") == call["slot"]
                for e in helper.get("memory_evidence", [])
            ):
                marker = {"kind": "typed_reinterpretation", "param": origin}
                if marker not in evidence:
                    evidence.append(marker)
            pending.append((owner, helper, call["slot"], origin))
    for index, param in enumerate(function.get("params", [])[1:]):
        marker = {"kind": "typed_reinterpretation", "param": index}
        declared = param.get("pointee", {})
        if declared.get("kind") == "void" or (
            declared.get("kind") == "int" and declared.get("size") == 1
        ):
            casts = [
                e.get("native_type", {})
                for e in evidence
                if e.get("param") == index and e.get("kind") == "record_cast"
            ]
            # A copy and a cast of the same declaration still establish
            # one type for cross-unit helper measurements.
            if len(casts) == 1 or (
                casts
                and casts[0].get("record")
                and all(t.get("record") == casts[0]["record"] for t in casts)
            ):
                declared = casts[0]
        if (
            declared
            and marker not in evidence
            and _helper_reinterprets(
                functions, unit, function, index, declared, layout_checks, lookup
            )
        ):
            evidence.append(marker)
    for _, helper, arguments in _helper_calls(functions, unit, function, lookup):
        for item in helper.get("memory_evidence", []):
            if item.get("kind") != "buffer":
                continue
            pointer, length = item["param"] + 1, item["length_param"] + 1
            if not 0 <= pointer < len(arguments) or not 0 <= length < len(arguments):
                continue
            pointer, length = arguments[pointer], arguments[length]
            if pointer is None or length is None or pointer < 0 or length < 0:
                continue
            mapped = dict(item, param=pointer, length_param=length)
            if mapped not in evidence:
                evidence.append(mapped)
    return dict(function, memory_evidence=evidence, _helper_layout_checks=layout_checks)
