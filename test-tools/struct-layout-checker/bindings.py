"""Resolve extracted registration facts with WAMR's table lookup semantics."""
from collections import defaultdict
from pathlib import Path

from report import finding
from signatures import feature_enabled


def _source(value):
    return str(Path(value).resolve()) if value else ""


def _prototype(fn):
    return ([t.get("canonical", t.get("spelling")) for t in fn.get("params", [])],
            fn.get("result", {}).get("canonical", fn.get("result", {}).get("spelling")))


def _function(name, source, facts, identity=None):
    local = [fn for unit in facts if _source(unit.get("source")) == _source(source)
             for fn in unit.get("functions", []) if fn.get("name") == name]
    identified = [fn for fn in local if identity and fn.get("id") == identity]
    if identified:
        local = identified
        defined = next((fn for fn in local if fn.get("defined")), None)
        if defined:
            return defined
    internal = [fn for fn in local if fn.get("internal")]
    if internal:
        return next((fn for fn in internal if fn.get("defined")), internal[0])
    external = [fn for unit in facts for fn in unit.get("functions", [])
                if fn.get("name") == name and not fn.get("internal") and fn.get("defined")]
    identified_external = [fn for fn in external if identity and fn.get("id") == identity]
    if identified_external:
        external = identified_external
    elif identified:
        # A matching prototype may live in a header while the definition has
        # a different canonical declaration location. Retain overload types.
        external = [fn for fn in external if _prototype(fn) == _prototype(identified[0])]
    if len(external) == 1:
        return external[0]
    if len(external) > 1:
        return None
    return local[0] if local else None


def _features(facts, profile):
    """Validate the profile against the preprocessed native build settings."""
    findings = []
    aliases = {"WASM_ENABLE_REF_TYPES": "reference_types", "WASM_ENABLE_GC": "gc",
               "WASM_ENABLE_STRINGREF": "stringref", "WASM_ENABLE_MEMORY64": "memory64"}
    effective_features = {}
    for macro, name in aliases.items():
        values = [u["feature_macros"][macro] for u in facts if macro in u.get("feature_macros", {})]
        if any(type(value) is not int or value not in (0, 1) for value in values):
            findings.append(finding("unverified", "FEATURE_CONFIG", "unresolved native feature macro %s" % macro))
            continue
        if len(set(values)) > 1:
            findings.append(finding("unverified", "FEATURE_CONFIG", "contradictory native feature macro %s" % macro))
            continue
        if values:
            enabled = bool(values[0])
            effective_features[name] = enabled
            for key in (name, macro):
                if key in profile.get("features", {}):
                    declared = feature_enabled(profile["features"], key, key)
                    if declared != enabled:
                        findings.append(finding("unverified", "FEATURE_CONFIG", "profile %s contradicts native %s=%d" % (key, macro, values[0])))
    return effective_features, findings


def _reachable_calls(facts, roots):
    edges = defaultdict(set)
    for unit in facts:
        for edge in unit.get("call_edges", []):
            edges[edge["caller"]].add(edge["function"])
    reachable, pending = set(roots), list(roots)
    while pending:
        for callee in edges[pending.pop()] - reachable:
            reachable.add(callee)
            pending.append(callee)
    return [(unit, call) for unit in facts for call in unit.get("registration_calls", [])
            if call["caller"] in reachable]


def providers(facts, profile):
    """Return active rows and inventory findings.

    Explicit profile providers are a reviewed registration sequence, earliest
    first. Otherwise follow extracted calls reachable from profile roots.
    Unknown or contradictory bindings produce incomplete coverage findings.
    """
    rows, tables, getters = [], {}, defaultdict(list)
    effective_features, findings = _features(facts, profile)
    changed_external = {name for unit in facts for name in unit.get("dynamic_tables", [])}
    for unit in facts:
        source = _source(unit.get("source"))
        for table in unit.get("tables", []):
            key = (source, table["name"])
            if key in tables and tables[key] != table:
                findings.append(finding("unverified", "TABLE_AMBIGUOUS", "conflicting extracted table %s" % (key,)))
            tables[key] = table
            if table.get("dynamic") or (table["name"] in changed_external and not table.get("internal")):
                findings.append(finding("unverified", "TABLE_DYNAMIC", "registration table is modified at runtime: %s" % (key,)))
        for getter in unit.get("getters", []):
            getters[getter["function"]].append(dict(getter, source=source))
    bindings = profile.get("providers")
    if bindings is None:
        bindings = []
        calls = _reachable_calls(facts, profile.get("roots", []))
        # Across multiple root functions, source order alone proves no runtime
        # initialization ordering. Require a reviewed provider sequence.
        callers = {call.get("caller") for _, call in calls}
        if len(callers) > 1:
            findings.append(finding("unverified", "PROVIDER_ORDER", "multiple registration callers need a reviewed provider order"))
        for unit, call in calls:
            binding = dict(call, source=_source(unit.get("source")))
            if call.get("unresolved"):
                findings.append(finding("unverified", "PROVIDER_DYNAMIC", "registration flow or arguments are unresolved"))
            if call.get("conditional") and not call.get("count_guard"):
                findings.append(finding("unverified", "PROVIDER_DYNAMIC", "conditional registration needs a reviewed provider mapping"))
            getter_name = call.get("getter")
            if getter_name:
                options = [g for g in getters.get(getter_name, [])
                           if not g.get("internal") or g["source"] == binding["source"]]
                if len(options) != 1:
                    findings.append(finding("unverified", "GETTER_UNRESOLVED", "cannot uniquely resolve getter %s" % getter_name))
                    continue
                getter = options[0]
                if getter.get("unresolved"):
                    findings.append(finding("unverified", "GETTER_UNRESOLVED", "getter has unresolved control flow or return values"))
                binding.update(source=getter["source"], table=getter.get("table"),
                               count=getter.get("count") if call.get("count") is None else call["count"])
                if binding.get("module") is None:
                    binding["module"] = getter.get("module")
            bindings.append(binding)
        if not calls and tables:
            findings.append(finding("unverified", "PROVIDERS_MISSING", "tables exist but no active registration roots or mappings establish providers"))
    for order, binding in enumerate(bindings):
        key = (_source(binding.get("source")), binding.get("table"))
        table = tables.get(key)
        count = binding.get("count")
        if (table is None or not isinstance(count, int) or isinstance(count, bool)
                or count < 0 or count > len(table.get("rows", []))
                or not isinstance(binding.get("module"), str)
                or binding.get("mode", "normal") not in ("normal", "raw")):
            findings.append(finding("unverified", "PROVIDER_MAPPING", "invalid or stale provider mapping for %s" % (key,)))
            continue
        active = table["rows"][:count]
        names = [row.get("name") for row in active]
        if len(set(names)) != len(names):
            findings.append(finding("unverified", "DUPLICATE_PROVIDER", "duplicate symbols within %s make binary lookup ambiguous" % (key,)))
            continue
        for row in active:
            if not isinstance(row.get("name"), str):
                findings.append(finding("unverified", "PROVIDER_ROW", "registration name is unresolved"))
                continue
            fn = _function(row.get("function"), key[0], facts, row.get("function_id"))
            rows.append({"module": binding["module"], "field": row["name"],
                         "mode": binding.get("mode", "normal"), "source": key[0],
                         "table": binding["table"], "index": row.get("index"),
                         "order": order, "signature": row.get("signature"),
                         "signature_state": row.get("signature_state"),
                         "signature_known": row.get("signature_known", True),
                         "features": dict(effective_features),
                         "function": fn, "location": row.get("location", ""),
                         "registration_location": binding.get("location", ""),
                         "attachment": row.get("attachment")})
    return rows, findings


def resolve(import_, providers):
    """Newest table first, exact name then one leading underscore fallback."""
    if import_.get("kind", "function") != "function":
        return None
    module, field = import_["module"], import_["field"]
    tables = defaultdict(list)
    for row in providers:
        if row["module"] == module:
            tables[row["order"]].append(row)
    for order in sorted(tables, reverse=True):
        names = {row["field"]: row for row in tables[order]}
        if field in names:
            return names[field]
        if field.startswith("_") and field[1:] in names:
            return names[field[1:]]
    return None
