"""Select typed guest facades and resolve equivalent import declarations."""

from .compare import type_shape


def _normalize(fn, unit):
    result = dict(fn)
    if (
        fn.get("variadic")
        and unit.get("target", "").startswith("wasm32")
        and fn.get("calling_convention", "c") == "c"
    ):
        result["variadic"] = False
        result["params"] = [
            *fn["params"],
            {
                "kind": "pointer",
                "size": 4,
                "align": 4,
                "pointee": {"kind": "int", "size": 1, "align": 1, "signed": False},
                "variadic_buffer": True,
            },
        ]
    if fn.get("import_attributes") and "forwarding_import" not in fn:
        result["raw_import"] = True
    return result


def find_candidates(imp, units, provider=None):
    """Prefer a typed C wrapper that directly forwards to the imported function."""

    def matches(decl):
        return (decl["module"], decl["field"]) == (imp["module"], imp["field"])

    builtin = (
        provider
        and provider["table"] == "native_symbols_libc_builtin"
        and imp["module"] == "env"
        and provider.get("field") == imp["field"]
    )
    direct, wrappers, system = [], [], []
    bypassed = []
    for unit in units:
        facades = set()
        for fn in unit["functions"]:
            if "forwarding_import" in fn and matches(fn["forwarding_import"]):
                facades.add(fn["name"])
                wrappers.append((_normalize(fn, unit), unit))
            elif "module" in fn and matches(fn):
                direct.append((_normalize(fn, unit), unit))
            elif builtin and fn.get("system_declaration") and fn["name"] == imp["field"]:
                system.append((_normalize(fn, unit), unit))
        # Check every unit, even when only another unit defines a facade.
        bypassed.extend(
            {
                "caller": use.get("caller") or "<file scope>",
                "location": use.get("location", unit.get("source", "?")),
            }
            for use in unit.get("import_uses", [])
            if matches(use) and (not use["direct"] or use["caller"] not in facades)
        )
    if wrappers and bypassed:
        return [
            (dict(fn, facade_bypassed=True, untyped_import_uses=bypassed), owner)
            for fn, owner in direct or system
        ]
    return wrappers or [
        (dict(fn, untyped_import_uses=bypassed), owner) for fn, owner in direct or system
    ]


def _shape(fn, unit):
    params, result, imported_result = type_shape(
        [fn["params"], fn["result"], fn.get("forwarding_import", {}).get("result")], unit
    )
    return (
        fn.get("calling_convention", "c"),
        fn.get("variadic", False),
        params,
        result,
        imported_result,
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
