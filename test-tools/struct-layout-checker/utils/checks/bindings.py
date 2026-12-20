"""Bind static NativeSymbol registrations to their C definitions."""

from collections import defaultdict

from ..compiler.path_mapping import source_position
from ..reporting.findings import finding
from .compare import type_shape
from .registration_statements import Registration, apply_statements


def _review_calls(units, functions):
    """Map each reviewable helper invocation to its original registration."""
    definitions = {}
    for unit in units:
        for call in unit["registration_calls"]:
            if call.get("review_helper"):
                definitions[unit["source"], call["caller"]] = (unit, call)
    expanded, replaced = {}, set()
    for unit in units:
        for call in unit["registration_calls"]:
            if call["mode"] != "candidate":
                continue
            owner, fn = _lookup(functions, unit, call["function"])
            if not fn:
                continue
            definition = definitions.get((owner["source"], call["function"]))
            if definition:
                scope, inner = definition
                expanded[id(call)] = dict(
                    call,
                    mode=inner["mode"],
                    unresolved=True,
                    helper_site=source_position(scope, inner["location"]),
                )
                replaced.add(id(inner))
    return expanded, replaced


def _registrations(units, functions, tables, getters, findings, statements):
    """Resolve direct calls to proved forwarding functions in source order."""
    calls = []
    escaped, unknown = set(), set()
    expanded, replaced = _review_calls(units, functions) if statements else ({}, set())

    def mark_dynamic(unit, name=None, getter=None):
        owner = unit
        if getter:
            owner, definition = _lookup(getters, unit, getter)
            name = definition["table"] if definition and not definition["unresolved"] else None
        if name:
            _, table = _lookup(tables, owner, name)
            if table:
                escaped.add(id(table))
                return
        # A helper can return an interior row without being a table getter.
        # A write through it can affect any registration in the selection.
        if getter and (unit["source"], getter) not in unknown:
            unknown.add((unit["source"], getter))
            _, function = _lookup(functions, unit, getter)
            findings.append(
                finding(
                    "unverified",
                    "PROVIDER_UNRESOLVED",
                    f"cannot identify the modified table behind {getter}",
                    location=(function or {}).get("location", unit["source"]),
                )
            )

    for unit in units:
        for site in unit.get("symbol_consumers", []):
            _, helper = _lookup(functions, unit, site["function"])
            if not helper:
                findings.append(
                    finding(
                        "unverified",
                        "PROVIDER_UNRESOLVED",
                        f"unresolved symbol table consumer {site['function']}",
                        location=site["location"],
                    )
                )
        for site in unit.get("symbol_outputs", []):
            _, getter = _lookup(getters, unit, site["function"])
            if not getter or getter["unresolved"]:
                findings.append(
                    finding(
                        "unverified",
                        "PROVIDER_UNRESOLVED",
                        f"unproved symbol table output from {site['function']}",
                        location=site["location"],
                    )
                )
        for getter in unit.get("dynamic_getters", []):
            mark_dynamic(unit, getter=getter)
        for call in unit["registration_calls"]:
            if id(call) in replaced:
                continue
            call = expanded.get(id(call), call)
            if statements and call.get("review_rows") and call["mode"] != "candidate":
                # Keep every row unresolved until its own statement binds.
                calls.extend((unit, dict(row, unresolved=True)) for row in call["review_rows"])
                continue
            if call["function"] == "wasm_runtime_full_init" and call["count"] == 0:
                continue
            if call["mode"] == "reader":
                _, fn = _lookup(functions, unit, call["function"])
                if not fn or call["parameter"] not in fn.get("symbol_readers", ()):
                    mark_dynamic(unit, call["table"], call["getter"])
                continue
            if call["mode"] == "candidate":
                _, fn = _lookup(functions, unit, call["function"])
                mode = _forwarder_mode(functions, unit, call["function"])
                if not mode:
                    if (
                        not fn
                        or fn.get("registration_forwarder_target")
                        or fn.get("registration_forwarder")
                    ):
                        # An opaque helper's first argument can be a label.
                        # Defer the escape check until statements are matched.
                        calls.append((unit, dict(call, module=None)))
                    else:
                        mark_dynamic(unit, call["table"], call["getter"])
                    continue
                call = dict(call, mode=mode)
            for name in call.get("status_guards", []):
                _, getter = _lookup(getters, unit, name)
                if not getter or getter["unresolved"] or getter.get("status") != 0:
                    call = dict(call, unresolved=True)
                    break
            if _failure_may_register(functions, unit, call.get("failure_helpers", [])):
                call = dict(call, unresolved=True)
            calls.append((unit, call))
    resolved = [_resolve_call(unit, call, tables, getters) for unit, call in calls]
    if statements:
        apply_statements(resolved, tables, statements, findings)
    for item in resolved:
        if item.call["mode"] == "candidate":
            mark_dynamic(item.unit, item.call["table"], item.call["getter"])
    return resolved, escaped


def _resolve_call(unit, call, tables, getters):
    """Collect proved operands and preserve the original site for review."""
    source = unit
    name, module, count = call["table"], call["module"], call["count"]
    gap = None
    if call["getter"]:
        source, getter = _lookup(getters, unit, call["getter"])
        if not getter or getter["unresolved"]:
            gap = "GETTER_UNRESOLVED", f"cannot resolve getter {call['getter']}"
        else:
            name = getter["table"]
            module = module or getter["module"]
            if count is None and call.get("count_getter") == call["getter"]:
                count = getter["count"]
    source, table = _lookup(tables, source or unit, name)
    if call["mode"] == "candidate":
        gap = "PROVIDER_UNRESOLVED", f"unresolved helper {call['function']}"
        module = None
    elif not gap:
        if call["unresolved"] or (call["conditional"] and not call["count_guard"]):
            reason = "cannot determine registration at compile time"
            if call.get("loop_rejection"):
                reason += f", rejected loop statement at {call['loop_rejection']}"
            gap = "PROVIDER_DYNAMIC", reason
        elif not table or not module or count is None or not 0 <= count <= len(table["rows"]):
            gap = "PROVIDER_UNRESOLVED", f"cannot determine module, table or count for {name}"
    return Registration(
        unit, dict(call, table=name, module=module, count=count), source, table, gap
    )


def _forwarder_mode(functions, unit, name):
    """Follow uniquely resolved forwarding bodies while detecting cycles."""
    seen = set()
    while name:
        unit, function = _lookup(functions, unit, name)
        if not function:
            return None
        key = unit["source"], name
        if key in seen:
            return None
        seen.add(key)
        if _failure_may_register(functions, unit, function.get("forwarder_helpers", [])):
            return None
        if function.get("registration_forwarder"):
            return function["registration_forwarder"]
        name = function.get("registration_forwarder_target")
    return None


def _failure_may_register(functions, unit, helpers):
    """Check selected helper bodies once per call graph node."""
    pending = [(unit, name) for name in helpers]
    seen = set()
    registration_names = {
        "wasm_runtime_register_natives",
        "wasm_native_register_natives",
        "wasm_runtime_register_natives_raw",
        "wasm_native_register_natives_raw",
        "wasm_runtime_full_init",
        "<indirect>",
    }
    while pending:
        scope, name = pending.pop()
        if name in registration_names:
            return True
        key = scope["source"], name
        if key in seen:
            continue
        seen.add(key)
        owner, helper = _lookup(functions, scope, name)
        if helper:
            pending.extend((owner, callee) for callee in helper.get("called_functions", []))
        elif functions.get((scope["source"], name)) or functions.get((None, name)):
            return True
    return False


def _features(units, findings):
    features = {}
    unknown = [unit["source"] for unit in units if unit.get("feature_macros_lost")]
    if unknown:
        features["preprocessed"] = unknown
        features["unknown"] = True
    for macro, name in (
        ("REF_TYPES", "reference_types"),
        ("GC", "gc"),
        ("STRINGREF", "stringref"),
        ("MEMORY64", "memory64"),
    ):
        values = {
            v
            for u in units
            for k, v in u["feature_macros"].items()
            if k in ("WASM_ENABLE_" + macro, "WAMR_BUILD_" + macro)
        }
        if len(values) > 1 or not values <= {0, 1}:
            features["unknown"] = True
            findings.append(
                finding(
                    "unverified",
                    "FEATURE_CONFIG",
                    f"unresolved or conflicting native settings for {macro}",
                )
            )
        features[name] = values == {1}
    return features


def _index(units, collection, key):
    """Keep file-local symbols separate from external definitions."""
    index = defaultdict(list)
    for unit in units:
        for item in unit[collection]:
            if item.get("defined", True):
                scope = unit["source"] if item.get("internal") else None
                index[scope, item[key]].append((unit, item))
    return index


def _lookup(index, unit, name):
    matches = index.get((unit["source"], name)) or index.get((None, name), [])
    return matches[0] if len(matches) == 1 else (None, None)


def _changes_pointee(unit, declared, owner, observed):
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


def _helper_calls(functions, unit, function):
    """Yield direct calls whose callee and parameter positions are known."""
    for call in function.get("memory_evidence", []):
        if call.get("kind") != "helper_call":
            continue
        owner, helper = _lookup(functions, unit, call["function"])
        if not helper or (call["internal"] and owner["source"] != unit["source"]):
            continue
        arguments = call["arguments"]
        if len(arguments) == len(helper.get("params", [])):
            yield owner, helper, arguments


def _helper_reinterprets(functions, unit, function, index, declared, layout_checks):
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
        return _changes_pointee(unit, declared, owner, observed)

    pending = [(unit, function, index)]
    seen = set()
    while pending:
        scope, caller, source = pending.pop()
        for owner, helper, arguments in _helper_calls(functions, scope, caller):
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


def _helper_memory(functions, unit, function):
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
                owner, helper = _lookup(functions, unit, call["function"])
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
            owner, helper = _lookup(functions, scope, call["function"])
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
            and _helper_reinterprets(functions, unit, function, index, declared, layout_checks)
        ):
            evidence.append(marker)
    for _, helper, arguments in _helper_calls(functions, unit, function):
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


def providers(units, statements=()):
    rows, findings, owners = [], [], {}
    features = _features(units, findings)
    tables = _index(units, "tables", "name")
    getters = _index(units, "getters", "function")
    functions = _index(units, "functions", "name")
    modified = {name for u in units for name in u["dynamic_tables"]}
    calls, escaped = _registrations(units, functions, tables, getters, findings, statements)
    registrations = []
    sorted_extent = defaultdict(int)

    def incomplete(call, code, message):
        findings.append(
            finding(
                "unverified",
                code,
                message,
                location=call["location"],
                registration_module=call.get("module"),
            )
        )

    for unit, call, source, table, gap in calls:
        name, module, count = call["table"], call["module"], call["count"]
        # WAMR sorts the registered prefix in place. A later registration
        # can change an earlier view even when its count is unknown.
        if table and call["mode"] != "candidate":
            limit = len(table["rows"]) if count is None or (gap and call["unresolved"]) else count
            sorted_extent[id(table)] = max(sorted_extent[id(table)], limit)
        if gap:
            incomplete(call, *gap)
            continue
        if (
            table.get("dynamic")
            or id(table) in escaped
            or (not table["internal"] and name in modified)
        ):
            incomplete(call, "TABLE_DYNAMIC", f"table {name} is modified at runtime")
            continue
        if count:
            registrations.append((unit, call, source, table, module, count))

    for order, (unit, call, source, table, module, count) in enumerate(registrations):
        name = table["name"]
        active = table["rows"][:count]
        names = {r["name"] for r in active}
        if not all(names):
            incomplete(call, "PROVIDER_ROW", f"unknown name in {name}")
            continue
        if len(names) != count:
            incomplete(call, "DUPLICATE_PROVIDER", f"duplicate symbol in {name}")
            continue
        tail = table["rows"][count : sorted_extent[id(table)]]
        largest = max(names)
        if any(not r["name"] or r["name"] <= largest for r in tail):
            incomplete(
                call,
                "TABLE_DYNAMIC",
                f"sorting a larger registration can change the prefix of {name}",
            )
            continue
        for symbol in active:
            field = symbol["name"]
            # Source order only determines precedence within one caller.
            caller = unit["source"], call["caller"]
            for lookup in (field, "_" + field):
                if owners.setdefault((module, lookup), caller) != caller:
                    incomplete(call, "PROVIDER_ORDER", f"ambiguous order for {module}.{lookup}")
                    break
            owner, fn = _lookup(functions, source, symbol["function"])
            if fn:
                fn = _helper_memory(functions, owner, fn)
            rows.append(
                dict(
                    symbol,
                    module=module,
                    field=field,
                    table=name,
                    order=order,
                    caller=caller,
                    mode=call["mode"],
                    features=features,
                    function=fn,
                    unit=owner,
                    target=source["target"],
                    registration_statement=call.get("registration_statement"),
                    branch_path=call.get("branch_path", []),
                    conditional_statement=bool(
                        call.get("registration_statement")
                        and call["conditional"]
                        and not call["count_guard"]
                    ),
                )
            )
    return rows, findings


def resolve(imp, rows):
    """WAMR tries the exact name then one underscore alias in each table, newest first."""
    field = imp["field"]
    matches = [
        r
        for r in rows
        if r["module"] == imp["module"] and (field == r["field"] or field == "_" + r["field"])
    ]
    if len({r.get("caller") for r in matches}) > 1:
        return None
    return max(matches, key=lambda r: (r["order"], field == r["field"]), default=None)


def resolve_alternatives(imp, rows):
    """A reviewed conditional call establishes its operands, not precedence over another path."""
    winner = resolve(imp, rows)
    if not winner:
        return [None]
    groups = defaultdict(list)
    for row in rows:
        if row["module"] == imp["module"] and row["caller"] == winner["caller"]:
            groups[row["order"]].append(row)
    choices = []
    for group in reversed(groups.values()):
        match = resolve(imp, group)
        if group[0]["conditional_statement"]:
            choices.append(match)
        elif match:
            # This call runs on every remaining path, so no earlier row can win.
            choices.append(match)
            break
    return choices


def independent_paths(options):
    """Only opposite arms prove two stated registrations are alternatives."""
    for index, row in enumerate(options):
        opposite = {-branch for branch in row["branch_path"]}
        if any(opposite.isdisjoint(other["branch_path"]) for other in options[:index]):
            return False
    return True
