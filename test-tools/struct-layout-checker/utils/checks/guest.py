"""Select typed guest facades and resolve equivalent import declarations."""

from copy import deepcopy


def _normalize(fn, unit):
    result = fn
    if (
        fn.get("variadic")
        and unit.get("target", "").startswith("wasm32")
        and fn.get("calling_convention", "c") == "c"
    ):
        result = deepcopy(fn)
        result["variadic"] = False
        result["variadic_lowering"] = "wasm32-buffer"
        result["params"].append(
            {
                "kind": "pointer",
                "size": 4,
                "align": 4,
                "pointee": {"kind": "int", "size": 1, "align": 1, "signed": False},
                "variadic_buffer": True,
            }
        )
    if fn.get("import_attributes") and "forwarding_import" not in fn:
        if result is fn:
            result = dict(fn)
        result["raw_import"] = True
    return result


def find_candidates(imp, units, provider=None):
    """Prefer a typed C wrapper that directly forwards to the imported function."""

    def matches(decl):
        return (decl["module"], decl["field"]) == (imp["module"], imp["field"])

    builtin = (provider and provider["table"] == "native_symbols_libc_builtin"
               and imp["module"] == "env" and provider.get("field") == imp["field"])
    direct, wrappers, system = [], [], []
    for unit in units:
        for fn in unit["functions"]:
            if "forwarding_import" in fn and matches(fn["forwarding_import"]):
                wrappers.append((_normalize(fn, unit), unit))
            elif "module" in fn and matches(fn):
                direct.append((_normalize(fn, unit), unit))
            elif builtin and fn.get("system_declaration") and fn["name"] == imp["field"]:
                system.append((_normalize(fn, unit), unit))
    # A facade establishes a memory type only when every observed raw-import
    # use is the direct call inside a recognized facade. An escaped raw import
    # or another caller can supply a different representation through i32.
    if wrappers:
        for unit in units:
            facades = {fn["name"] for fn in unit["functions"]
                       if "forwarding_import" in fn and matches(fn["forwarding_import"])}
            for use in unit.get("import_uses", []):
                if matches(use) and (not use["direct"] or use["caller"] not in facades):
                    return [(dict(fn, facade_bypassed=True), owner)
                            for fn, owner in direct or system]
    return wrappers or direct or system


def _shape(fn, unit):
    records = {r["id"]: r for r in unit["records"]}

    def semantic(value, active=()):
        if isinstance(value, list):
            return [semantic(v, active) for v in value]
        if not isinstance(value, dict):
            return value
        result = {
            k: deepcopy(v) if k == "values" else semantic(v, active)
            for k, v in value.items()
            if k not in ("name", "spelling", "canonical", "location", "id", "record", "source")
        }
        key = value.get("record")
        if key:
            if key not in records:
                result["record"] = key
            elif key in active:
                result["recursive_record"] = active.index(key)
            else:
                rec = records[key]
                result["record"] = {
                    k: semantic(v, (*active, key))
                    for k, v in rec.items()
                    if k not in ("id", "name", "spelling", "location", "fields")
                }
                # Field names remain part of the shared C contract.
                result["record"]["fields"] = [
                    dict(semantic(f, (*active, key)), name=f["name"])
                    for f in rec.get("fields") or []
                ]
        return result

    return (
        fn.get("calling_convention", "c"),
        fn.get("variadic", False),
        semantic(fn["params"]),
        semantic(fn["result"]),
    )


def resolve_declaration(candidates):
    """Resolve duplicates by C representation and calling convention."""
    if not candidates:
        return None, None
    first, unit = candidates[0]
    if len(candidates) == 1:
        return first, unit
    shape = _shape(first, unit)
    if any(_shape(other, u) != shape for other, u in candidates[1:]):
        return None, None
    return first, unit


def declaration_message(candidates):
    if not candidates:
        return "missing guest C declaration"
    locations = ", ".join(
        dict.fromkeys(fn.get("location", unit.get("source", "?")) for fn, unit in candidates)
    )
    return "conflicting guest C declarations at " + locations
