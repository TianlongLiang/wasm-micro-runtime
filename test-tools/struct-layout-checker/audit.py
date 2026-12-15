"""Join linked imports, selected registrations, C prototypes and memory facts."""
from collections import defaultdict

from bindings import providers, resolve
from contracts import check_memory
from emit_asserts import confirm_guards
from extract import build_identity, digest, read_guest, read_imports, read_native
from profile_io import load_profile
from report import STATUSES, finding, status, summarize
from signatures import check_lowering, check_wrapper


def _key(item):
    return item["module"], item["field"]


def _owner(units, fn):
    # A header can describe different layouts in different translation units.
    return next((u for u in units if any(f is fn for f in u["functions"])), {})


def _records(unit):
    return {rec["id"]: rec for rec in unit.get("records", [])}


def _reachable(types, records):
    """Follow type IDs only within their originating translation unit."""
    found, pending = {}, list(types)
    while pending:
        typ = pending.pop()
        for child in ("pointee", "element"):
            if child in typ:
                pending.append(typ[child])
        key = typ.get("record")
        if key in records and key not in found:
            found[key] = records[key]
            pending.extend(f["type"] for f in found[key]["fields"])
    return found


def _guest_function(imp, units, profile):
    """Use a reviewed typed facade when the actual import declaration erases roles."""
    mapping = next((d for d in profile.get("declarations", [])
                    if _key(d) == _key(imp)), None)
    matches = []
    for unit in units:
        if mapping and "source" in mapping and unit.get("source") != mapping["source"]:
            continue
        names = ({mapping["function"]} if mapping else
                 {d["function"] for d in unit["guest_declarations"]
                  if _key(d) == _key(imp)})
        for fn in unit["functions"]:
            if fn["name"] in names:
                types = fn["params"] + [fn.get("result", {})]
                view = (fn, _reachable(types, _records(unit)))
                if view not in matches:
                    matches.append(view)
    if len(matches) > 1 or (mapping and not matches):
        raise ValueError(f"cannot uniquely bind guest declaration for {imp['module']}.{imp['field']}")
    return matches[0][0] if matches else None


def _record_report(guard):
    """Keep a complete trace for nested fields, including renamed fields."""
    native, guest = guard["record"], guard["guest"]
    contract = guard["contract"]
    names = contract.get("fields", {})
    fields = {f["name"]: f for f in native["fields"]}
    result = {"path": guard["path"], "fields": [
        {"guest": f, "native": fields.get(names.get(f["name"], f["name"]))}
        for f in guest["fields"]]}
    for key, record in (("native", native), ("guest", guest)):
        result[key] = record["id"]
        result[key + "_layout"] = _reachable([{"record": record["id"]}], contract[key + "_records"])
    return result


def _record_paths(contracts, native, guest):
    paths = {f"param[{c['param']}]" for c in contracts
             if (c["kind"] in ("record", "record_array")
                  or (c["kind"] == "offset" and c.get("native") and c.get("guest")))}
    for params in ((native or {}).get("params", [])[1:], (guest or {}).get("params", [])):
        for index, typ in enumerate(params):
            if typ.get("pointee", {}).get("kind") == "record":
                paths.add(f"param[{index}]")
    return paths


def _inventory(rows, profile):
    keys = {r["module"] + "." + r["field"] for r in rows}
    expected = set(profile["expected"])
    findings = [finding("unverified", "INVENTORY", f"{label} provider {name}")
                for label, names in [("missing", expected - keys), ("unexpected", keys - expected)]
                for name in sorted(names)]
    for rule in profile.get("narrow", []):
        matches = [row for row in rows if _key(row) == _key(rule) and row["function"]]
        idx = rule["param"] + 1
        if len(matches) == 1:
            params = matches[0]["function"]["params"]
            if idx < len(params) and params[idx].get("size") == rule["size"]:
                continue
        findings.append(finding("unverified", "STALE_MAPPING", "narrow rule has no unique matching adapter",
                                module=rule["module"], field=rule["field"]))
    return findings


def _provider(row):
    return {k: row[k] for k in ("module", "field", "table", "index", "mode", "location",
                                "signature", "registration_location", "order")}


def _check_binding(imp, row, native, guest, profile, groups):
    """Annotate one resolved import and group its verified guards by native source."""
    fn = row["function"]
    declaration = _guest_function(imp, guest, profile)
    imp.update(provider=_provider(row), wrapper=fn, guest=declaration)

    call = check_lowering(declaration, imp)
    prototype = []
    for issue in check_wrapper(row, profile, imp):
        if issue["code"].startswith(("IMPORT", "SIGNATURE")):
            call.append(issue)
        else:
            prototype.append(issue)
    imp["call"] = status(call)
    imp["prototype"] = status(prototype)
    if not prototype and any(f["code"].startswith("SIGNATURE") for f in call):
        imp["prototype"] = "not_applicable"

    host_unit = _owner(native, fn)
    guest_unit = _owner(guest, declaration)
    contracts = [c for c in profile.get("contracts", []) if _key(c) == _key(imp)]
    memory_profile = {"contracts": contracts, "native_endian": host_unit.get("endian"),
                      "guest_endian": guest_unit.get("endian")}
    memory, guards = check_memory(dict(row, field=imp["field"]), declaration, memory_profile,
                                  _records(host_unit), _records(guest_unit))
    imp["contracts"] = contracts
    imp["records"] = [_record_report(g) for g in guards]
    imp["records_required"] = len(_record_paths(contracts, fn, declaration))
    pointers = any(t["kind"] == "pointer" for t in (fn or {}).get("params", [])[1:])
    imp["memory"] = status(memory) if memory or guards or pointers or contracts else "not_applicable"
    if "*" in (row["signature"] or "").replace("*~", ""):
        imp["bounds"] = "A bare * checks one byte. The full pointee range is a runtime obligation."
    if guards and imp["memory"] == "verified":
        groups[host_unit["source"]].extend(guards)
    return call + prototype + memory


def _check_imports(imports, rows, native, guest, profile, findings, coverage):
    complete = not findings
    external = {_key(e): e for e in profile.get("external", [])}
    seen, excluded, used = set(), set(), set()
    groups = defaultdict(list)
    for imp in imports:
        key = _key(imp)
        if imp["kind"] != "function":
            imp.update(status="not_applicable", exclusion="non-function")
            continue
        if key in external:
            excluded.add(key)
            imp.update(status="not_applicable", exclusion=external[key])
            continue

        seen.add(key)
        row = resolve(imp, rows)
        if row is None:
            severity = "mismatch" if complete else "unverified"
            imp.update(call=severity, prototype="not_applicable", memory="not_applicable")
            issues = [finding(severity, "MISSING_PROVIDER", "no matching registration")]
        else:
            used.add((row["order"], row["index"]))
            issues = _check_binding(imp, row, native, guest, profile, groups)
        imp["status"] = status(issues)
        findings.extend(dict(item, module=imp["module"], field=imp["field"], ordinal=imp["ordinal"],
                             location=row["location"] if row else "") for item in issues)

    required = [i for i in imports if "exclusion" not in i]
    if not required and not profile.get("allow_empty"):
        findings.append(finding("unverified", "NO_COVERAGE", "no required function imports"))
    for section in ("contracts", "declarations", "external"):
        for mapping in profile.get(section, []):
            if _key(mapping) not in (excluded if section == "external" else seen):
                findings.append(finding("unverified", "STALE_MAPPING", f"{section} entry has no matching import",
                                        module=mapping["module"], field=mapping["field"]))

    # Count imports once, regardless of the number of field diagnostics.
    coverage.update(imports=len(imports), required=len(required), excluded=len(imports) - len(required),
                    resolved=sum("provider" in i for i in required), unused=len(rows) - len(used),
                    wrappers_checked=sum(i.get("wrapper") is not None for i in required),
                    records_required=sum(i.get("records_required", 0) for i in required),
                    records_checked=sum(len(i.get("records", [])) for i in required))
    for state in STATUSES:
        coverage[state] = sum(i["status"] == state for i in required)
    inventory = [dict(_provider(r), used=(r["order"], r["index"]) in used) for r in rows]
    return inventory, groups


def audit(args):
    profile = load_profile(args.profile)
    if args.command == "capture":
        read_imports(args.wasm)
        units = read_guest(profile, args.wasm, capture=True)
        return summarize([], {"captured": len(units)})

    native = read_native(profile)
    build = {"native": [build_identity(unit) for unit in native]}
    rows, findings = providers(native, profile)
    findings.extend(_inventory(rows, profile))
    if not rows and not profile.get("allow_empty"):
        findings.append(finding("unverified", "NO_COVERAGE", "no active providers"))
    coverage = {"rows": sum(len(t["rows"]) for u in native for t in u["tables"]),
                "providers": len(rows)}
    if args.command == "lint":
        inventory = []
        for row in rows:
            issues = check_wrapper(row, profile)
            inventory.append(dict(_provider(row), wrapper=row["function"], status=status(issues)))
            findings.extend(dict(item, module=row["module"], field=row["field"],
                                 location=row["location"]) for item in issues)
        coverage["wrappers_checked"] = sum(r["function"] is not None for r in rows)
        return summarize(findings, coverage, providers=inventory, profile=profile["id"], build=build)

    imports = read_imports(args.wasm)
    guest = read_guest(profile, args.wasm)
    build["guest"] = [unit["build"] for unit in guest]
    inventory, groups = _check_imports(imports, rows, native, guest, profile, findings, coverage)
    findings.extend(confirm_guards(native, groups, profile, build, args))
    evidence = "declared" if "schema" in profile.get("guest", {}) else "captured"
    return summarize(findings, coverage, profile=profile["id"], imports=imports, providers=inventory,
                     sha256=digest(args.wasm), build=build, evidence=evidence if guest else "linked types only")
