"""Match linked Wasm functions to the guest declarations and native C wrappers."""

import subprocess
from pathlib import Path
from typing import NamedTuple

from .checks.bindings import providers, resolve
from .checks.compare import compare_scalar_enums
from .checks.contracts import check_memory
from .checks.guest import declaration_message, find_candidates, resolve_declaration
from .checks.layout_only import check_layout
from .checks.signatures import check_lowering, check_wrapper
from .compiler.batches import header_records, measure_units, native_probe_count
from .compiler.ccac import measure_wrappers
from .compiler.discovery import read_imports, read_units
from .compiler.process import timeout, timeout_scope
from .reporting.findings import STATUSES, finding, status, summarize
from .reporting.waivers import apply_waivers

INPUT_ERRORS = (
    ValueError,
    OSError,
    KeyError,
    TypeError,
    subprocess.SubprocessError,
    StopIteration,
    IndexError,
)


def input_error(exc):
    return summarize([finding("unverified", "INPUT", f"{type(exc).__name__}: {exc}")], {})


class GuestModule(NamedTuple):
    """One linked module and its independently measured guest declarations."""

    imports: list
    linked: list
    declarations: list
    coverage: dict
    shared: list


def _check_import(imp, row, declaration, registrations_complete, scalar_enums=False):
    issues = []
    fn, unit = declaration
    if fn is None:
        issues.append(finding("unverified", "GUEST_DECLARATION", imp["declaration_error"]))
    else:
        issues.extend(check_lowering(fn, imp))
    if not row:
        if not registrations_complete:
            return issues + [
                finding(
                    "unverified",
                    "PROVIDER_UNRESOLVED",
                    "incomplete registrations prevent provider lookup",
                )
            ]
        return issues + [finding("mismatch", "MISSING_PROVIDER", "no matching registration")]
    issues.extend(check_wrapper(row, dict(imp, guest=fn)))
    imp["signature"] = row["signature"]
    if fn and row["function"] and row["mode"] != "raw" and not row["function"].get("probe_error"):
        imp["wrapper"] = row["function"]["name"]
        if scalar_enums:
            imp["scalar_enums"], differences = compare_scalar_enums(fn, row["function"])
            issues.extend(differences)
        memory, imp["records"] = check_memory(row, fn, row["unit"], unit)
        notes = [item for item in memory if item["code"] == "UNUSED_POINTER"]
        if notes:
            imp["notes"] = [dict(path=item["path"], message=item["message"]) for item in notes]
        issues.extend(item for item in memory if item["code"] != "UNUSED_POINTER")
    return issues


def _guest(database, wasm, target, rows, headers=()):
    imports = [i for i in read_imports(wasm) if i["kind"] == "function"]
    guest = read_units(database, "guest", target)
    linked = [resolve(imp, rows) for imp in imports]
    candidates = [find_candidates(imp, guest, row) for imp, row in zip(imports, linked)]
    shared = header_records(guest, headers)
    coverage = {"imports": len(imports)}
    measure_units(
        (pair for group in candidates for pair in group), coverage, "guest", headers=shared
    )
    declarations = [resolve_declaration(group) for group in candidates]
    for imp, group, (fn, _) in zip(imports, candidates, declarations):
        if fn is None:
            imp["declaration_error"] = declaration_message(group)
    return GuestModule(imports, linked, declarations, coverage, shared)


def _check_module(prepared, native_findings, native_coverage, scalar_enums=False):
    imports, linked, declarations, coverage, _ = prepared
    findings = list(native_findings)
    coverage.update(native_coverage)
    registrations_complete = coverage["providers"] > 0 and all(
        f["code"] == "FEATURE_CONFIG" for f in findings
    )
    if not imports:
        findings.append(finding("unverified", "NO_COVERAGE", "no function imports"))
    for imp, row, declaration in zip(imports, linked, declarations):
        issues = _check_import(imp, row, declaration, registrations_complete, scalar_enums)
        imp["status"] = status(issues)
        findings.extend(
            dict(
                f, module=imp["module"], field=imp["field"], location=row["location"] if row else ""
            )
            for f in issues
        )
    coverage["records_checked"] = sum(len(i.get("records", [])) for i in imports)
    if scalar_enums:
        coverage["scalar_enums_checked"] = sum(len(i.get("scalar_enums", [])) for i in imports)
    for state in STATUSES:
        coverage[state] = sum(i["status"] == state for i in imports)
    return summarize(findings, coverage, imports=imports)


def _audit(args):
    database = Path(args.native_db)
    if database.is_dir():
        database /= "compile_commands.json"
    if args.command != "lint":
        if args.command == "layout" and len(args.wasm) != 1:
            raise ValueError("layout requires exactly one --wasm")
        targets = args.guest_target or [None]
        if len(args.wasm) != len(targets):
            raise ValueError("supply one --guest-target per --wasm for multiple apps")
        guest_db = args.guest_db or database.with_name("guest_commands.json")
        if args.command == "layout":
            guest = _guest(guest_db, args.wasm[0], targets[0], [], args.shared_header)
            return check_layout(
                args, guest.imports, guest.declarations, guest.coverage, guest.shared
            )

    rows, findings = providers(
        read_units(database, "native", args.native_target, args.native_path_map)
    )
    coverage = {"providers": len(rows)}
    if not rows:
        findings.append(finding("unverified", "NO_COVERAGE", "no static native providers"))
    if args.command == "lint":
        measure_wrappers(rows)
        entries = []
        for index, row in enumerate(rows):
            issues = check_wrapper(row)
            identity = dict(
                module=row["module"],
                field=row["field"],
                location=row["location"],
                provider_index=index,
            )
            entries.append(
                dict(
                    identity,
                    status=status(issues),
                    table=row["table"],
                    signature=row["signature"],
                    mode=row["mode"],
                    wrapper=(row["function"] or {}).get("name"),
                )
            )
            findings.extend(dict(f, **identity) for f in issues)
        for state in STATUSES:
            coverage[state] = sum(p["status"] == state for p in entries)
        return summarize(findings, coverage, providers=entries)

    # Gather all requested roots before mutating the shared native facts.
    # No AST, record or command is reused across invocations.
    prepared, reports, needed = {}, [], {}
    for index, (wasm, target) in enumerate(zip(args.wasm, targets)):
        report = {"wasm": wasm, "guest_target": target}
        reports.append(report)
        try:
            module = _guest(guest_db, wasm, target, rows)
        except INPUT_ERRORS as exc:
            report.update(input_error(exc))
            continue
        prepared[index] = module
        for row in module.linked:
            if row:
                needed[id(row)] = row

    measure_wrappers(needed.values())
    measure_units(
        ((r["function"], r["unit"]) for r in needed.values() if r["mode"] != "raw"),
        coverage,
        "native",
    )
    for index, module in prepared.items():
        native_coverage = (
            coverage
            if len(reports) == 1
            else {
                "providers": len(rows),
                "native_records_probed": native_probe_count(module.linked),
            }
        )
        reports[index].update(
            _check_module(
                module, findings, native_coverage, getattr(args, "check_scalar_enums", False)
            )
        )
    if len(reports) == 1:
        return reports[0]
    return summarize([], dict(coverage, modules=len(reports)), modules=reports)


def run(args):
    """Run one CLI invocation with a scoped process time limit."""
    with timeout_scope(getattr(args, "timeout", None)):
        return _run(args)


def _run(args):
    try:
        timeout()
        result = _audit(args)
    except INPUT_ERRORS as exc:
        result = input_error(exc)
    except Exception as exc:
        result = summarize(
            [finding("unverified", "INTERNAL_ERROR", f"{type(exc).__name__}: {exc}")], {}
        )
    if args.command == "check" and len(getattr(args, "wasm", [])) > 1 and "modules" not in result:
        targets = args.guest_target or []
        reports = []
        for index, wasm in enumerate(args.wasm):
            report = summarize([dict(f) for f in result["findings"]], {})
            report.update(wasm=wasm, guest_target=targets[index] if index < len(targets) else None)
            reports.append(report)
        result = summarize(result["findings"], {"modules": len(reports)}, modules=reports)
    if args.command == "layout":
        result["scope"] = "layout"
    if args.command == "lint":
        result["scope"] = "lint"
        result.setdefault("providers", [])
    if args.waivers:
        apply_waivers(result, args.waivers)
    return result
