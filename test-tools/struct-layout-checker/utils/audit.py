"""Match linked Wasm functions to the guest declarations and native C wrappers."""
from pathlib import Path

from .bindings import providers, resolve
from .contracts import check_memory
from .extract import read_imports, read_units
from .report import STATUSES, finding, status, summarize
from .signatures import check_lowering, check_wrapper


def _layouts(fn, unit):
    """A shared header may have different layouts in two compilation units."""
    records = {r["id"]: r for r in unit["records"]}
    found, pending = {}, fn["params"] + [fn["result"]]
    while pending:
        typ = pending.pop()
        for key in ("pointee", "element"):
            if key in typ:
                pending.append(typ[key])
        key = typ.get("record")
        if key in records and key not in found:
            found[key] = records[key]
            pending.extend(f["type"] for f in found[key]["fields"] or [])
    return found


def _declaration(imp, units):
    """Prefer a typed C wrapper that directly forwards to the imported function."""
    def matches(decl):
        return (decl["module"], decl["field"]) == (imp["module"], imp["field"])

    direct, wrappers = [], []
    for unit in units:
        for fn in unit["functions"]:
            if "forwarding_import" in fn and matches(fn["forwarding_import"]):
                wrappers.append((fn, unit))
            elif "module" in fn and matches(fn):
                direct.append((fn, unit))
    candidates = wrappers or direct
    if not candidates:
        return None, None
    fn, unit = candidates[0]
    if any(other != fn or _layouts(other, u) != _layouts(fn, unit)
           for other, u in candidates[1:]):
        return None, None
    return fn, unit


def _check_import(imp, row, guest):
    issues = []
    fn, unit = _declaration(imp, guest)
    if fn is None:
        issues.append(finding("unverified", "GUEST_DECLARATION",
                              "missing or ambiguous guest C declaration"))
    else:
        issues.extend(check_lowering(fn, imp))
    if not row:
        return issues + [finding("mismatch", "MISSING_PROVIDER", "no matching registration")]
    issues.extend(check_wrapper(row, dict(imp, guest=fn)))
    imp["signature"] = row["signature"]
    if fn and row["function"] and row["mode"] != "raw":
        imp["wrapper"] = row["function"]["name"]
        memory, imp["records"] = check_memory(row, fn, row["unit"], unit)
        issues.extend(memory)
    return issues


def audit(args):
    database = Path(args.native_db)
    if database.is_dir():
        database /= "compile_commands.json"
    rows, findings = providers(read_units(database, "native"))
    coverage = {"providers": len(rows)}
    if not rows:
        findings.append(finding("unverified", "NO_COVERAGE", "no static native providers"))
    if args.command == "lint":
        for row in rows:
            findings.extend(dict(f, module=row["module"], field=row["field"],
                                 location=row["location"]) for f in check_wrapper(row))
        return summarize(findings, coverage)

    guest = read_units(args.guest_db or database.with_name("guest_commands.json"), "guest")
    imports = [i for i in read_imports(args.wasm) if i["kind"] == "function"]
    if not imports:
        findings.append(finding("unverified", "NO_COVERAGE", "no function imports"))
    for imp in imports:
        row = resolve(imp, rows)
        issues = _check_import(imp, row, guest)
        imp["status"] = status(issues)
        findings.extend(dict(f, module=imp["module"], field=imp["field"],
                             location=row["location"] if row else "") for f in issues)
    coverage.update(imports=len(imports), records_checked=sum(len(i.get("records", [])) for i in imports))
    for state in STATUSES:
        coverage[state] = sum(i["status"] == state for i in imports)
    return summarize(findings, coverage, imports=imports)
