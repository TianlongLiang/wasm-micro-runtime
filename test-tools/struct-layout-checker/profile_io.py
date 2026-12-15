"""Read versioned checker profiles. Never resolve paths against the caller's cwd."""
import json
from pathlib import Path


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique)


def _keys(obj, required, allowed):
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    if required - obj.keys():
        raise ValueError(f"missing profile keys: {sorted(required - obj.keys())}")
    if obj.keys() - allowed:
        raise ValueError(f"unknown profile keys: {sorted(obj.keys() - allowed)}")


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _resolve_builds(p, resolve):
    for side in ("native", "guest"):
        if side not in p:
            continue
        build = p[side]
        if side == "guest" and "schema" in build:
            _keys(build, {"schema"}, {"schema"})
            build["schema"] = resolve(build["schema"])
            continue
        keys = {"database", "sources", "target"}
        _keys(build, keys, keys | {"output"})
        if not isinstance(build["sources"], list) or not build["sources"] or not _name(build["target"]):
            raise ValueError(f"{side} requires selected sources and target")
        build["database"] = resolve(build["database"])
        build["sources"] = [resolve(s) for s in build["sources"]]
        if len(set(build["sources"])) != len(build["sources"]):
            raise ValueError("duplicate selected source")
    for provider in p.get("providers", []):
        keys = {"source", "module", "mode", "count", "table"}
        _keys(provider, keys, keys)
        provider["source"] = resolve(provider["source"])
        if (provider["source"] not in p["native"]["sources"]
                or not _name(provider["table"]) or not _name(provider["module"])
                or provider["mode"] not in ("normal", "raw")
                or type(provider["count"]) is not int or provider["count"] < 0):
            raise ValueError("invalid provider mapping")


def _validate_mappings(p, resolve):
    required_keys = {"external": {"provider", "reason"}, "declarations": {"function"},
                     "narrow": {"param", "size", "reason"}, "contracts": {"param", "kind"}}
    extra = {"declarations": {"source"}, "contracts": {
        "reason", "direction", "length_param", "count_param", "units", "guest",
        "native", "fields", "representations", "native_type"}}
    for key, names in required_keys.items():
        seen = set()
        for entry in p.get(key, []):
            keys = names | {"module", "field"}
            _keys(entry, keys, keys | extra.get(key, set()))
            if not all(_name(entry[k]) for k in keys - {"param", "size"}):
                raise ValueError(f"invalid {key} name or reason")
            if "param" in entry and (type(entry["param"]) is not int or entry["param"] < 0):
                raise ValueError("invalid parameter index")
            identity = (entry["module"], entry["field"], entry.get("param"))
            if identity in seen:
                raise ValueError(f"duplicate {key} entry: {identity}")
            seen.add(identity)
            if key == "narrow" and (type(entry["size"]) is not int or entry["size"] not in (1, 2)):
                raise ValueError("expected a one or two byte narrow parameter")
            if key == "declarations" and "source" in entry:
                entry["source"] = resolve(entry["source"])
                if entry["source"] not in p.get("guest", {}).get("sources", []):
                    raise ValueError("declaration source outside guest build")
            if key == "contracts":
                for field in ("fields", "representations"):
                    mapping = entry.get(field, {})
                    if not isinstance(mapping, dict) or not all(_name(v) for v in mapping.values()):
                        raise ValueError(f"invalid {field} mapping")
                if "count_param" in entry and "length_param" in entry:
                    raise ValueError("choose an element count or byte length")


def load_profile(path):
    path = Path(path).resolve()
    p = read_json(path)
    required = {"id", "version", "native", "expected"}
    _keys(p, required, required | {"guest", "features", "roots", "providers", "narrow",
                                  "contracts", "external", "allow_empty", "declarations"})
    if type(p["version"]) is not int or p["version"] != 1 or not _name(p["id"]):
        raise ValueError("expected version 1 and a nonempty profile id")

    def resolve(name):
        if not _name(name):
            raise ValueError("empty or invalid profile path")
        return str((path.parent / name).resolve())

    if isinstance(p["expected"], str):
        p["expected"] = read_json(resolve(p["expected"]))
    if ("roots" in p) == ("providers" in p) or not (p.get("roots") or p.get("providers")):
        raise ValueError("choose registration roots or ordered providers")
    features = p.get("features", {})
    _keys(features, set(), {"reference_types", "gc", "memory64", "stringref"})
    if any(type(v) is not bool for v in features.values()):
        raise ValueError("feature flags must be booleans")
    for name in ("roots", "expected", "contracts", "external", "providers", "narrow", "declarations"):
        if not isinstance(p.get(name, []), list):
            raise ValueError(f"{name} must be an array")
    if not all(_name(x) for x in p.get("roots", []) + p["expected"]):
        raise ValueError("roots and expected providers must be nonempty names")
    if "allow_empty" in p and type(p["allow_empty"]) is not bool:
        raise ValueError("allow_empty must be a boolean")
    if not p["expected"] and not p.get("allow_empty"):
        raise ValueError("empty expected providers without allow_empty")
    if len(p["expected"]) != len(set(p["expected"])):
        raise ValueError("duplicate expected provider")
    _resolve_builds(p, resolve)
    _validate_mappings(p, resolve)
    return p
