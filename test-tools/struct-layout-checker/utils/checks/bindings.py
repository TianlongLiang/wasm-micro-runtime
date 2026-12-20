"""Bind static NativeSymbol registrations to their C definitions."""

from collections import defaultdict

from ..compiler.path_mapping import source_position
from ..reporting.findings import finding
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


def providers(units, statements=(), *, implementation=False):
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
                if implementation:
                    from .implementation_helpers import helper_memory

                    fn = helper_memory(functions, owner, fn, _lookup)
                else:
                    fn = {
                        key: value
                        for key, value in fn.items()
                        if key not in ("memory_evidence", "_helper_layout_checks")
                    }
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
