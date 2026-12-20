"""Match linked Wasm functions to the guest declarations and native C wrappers."""

import subprocess
from pathlib import Path
from typing import NamedTuple

from .checks.bindings import independent_paths, providers, resolve_alternatives
from .checks.compare import compare_scalar_enums
from .checks.contracts import check_address_abi, check_declared_memory
from .checks.guest import declaration_message, find_candidates, resolve_declaration
from .checks.layout_only import check_layout
from .checks.registration_statements import read_statements
from .checks.signatures import check_lowering, check_wrapper, registration_signature
from .compiler.batches import Measurements, header_records
from .compiler.commands import replay_scope
from .compiler.ccac import measure_wrappers
from .compiler.discovery import read_imports, read_units
from .compiler.identity import toolchain_identity, compiler_identities, identity_scope
from .compiler.process import timeout, timeout_scope
from .reporting.baseline import apply_baseline
from .reporting.findings import STATUSES, finding, status, summarize
from .reporting.waivers import apply_waivers

INPUT_ERRORS = (ValueError, OSError, subprocess.SubprocessError)


def input_error(exc):
    return summarize([finding("unverified", "INPUT", f"{type(exc).__name__}: {exc}")], {})


class GuestModule(NamedTuple):
    """One linked module and its independently measured guest declarations."""

    imports: list
    linked: list
    declarations: list
    coverage: dict
    shared: list

    def rows(self):
        return (row for options in self.linked for row in options if row)


def _check_guest(imp, declaration, registrations_complete):
    issues = []
    fn, _ = declaration
    if fn is None:
        issues.append(finding("unverified", "GUEST_DECLARATION", imp["declaration_error"]))
    else:
        issues.extend(check_lowering(fn, imp))
    # A later registration can override even an exact match in a known table.
    # Only guest lowering is independent of the selected provider.
    imp["provider_complete"] = registrations_complete
    if not registrations_complete:
        issues.append(
            finding(
                "unverified",
                "PROVIDER_UNRESOLVED",
                "incomplete registrations prevent provider lookup",
            )
        )
    return issues


def _check_import(
    imp,
    row,
    declaration,
    registrations_complete,
    scalar_enums=False,
    *,
    memory_check=check_declared_memory,
):
    issues = _check_guest(imp, declaration, registrations_complete)
    if row:
        issues.extend(
            _check_provider(
                imp, row, declaration, registrations_complete, scalar_enums, memory_check
            )
        )
    elif registrations_complete:
        issues.append(finding("mismatch", "MISSING_PROVIDER", "no matching registration"))
    _levels(imp, issues)
    return issues


def _levels(imp, issues):
    """Keep the evidence verdicts before statements, waivers or baselines apply."""
    for item in issues:
        item.setdefault("level", "call_abi")
    imp["call_abi"] = status(f for f in issues if f["level"] == "call_abi")
    # Missing or ambiguous providers cannot establish a memory contract.
    imp.setdefault("shared_memory", "unverified")


def _check_provider(imp, row, declaration, registrations_complete, scalar_enums, memory_check):
    fn, unit = declaration
    issues = []
    signature = registration_signature(row)
    issues.extend(check_wrapper(row, dict(imp, guest=fn), signature))
    imp["signature"] = row["signature"]
    if fn and row["function"] and row["mode"] != "raw" and not row["function"].get("probe_error"):
        imp["wrapper"] = row["function"]["name"]
        issues.extend(check_address_abi(row, fn, signature))
        if scalar_enums:
            imp["scalar_enums"], differences = compare_scalar_enums(fn, row["function"])
            issues.extend(differences)
        memory, imp["records"] = memory_check(row, fn, row["unit"], unit, signature)
        notes = [item for item in memory if item["code"] == "UNUSED_POINTER"]
        if notes:
            imp["notes"] = [dict(path=item["path"], message=item["message"]) for item in notes]
        issues.extend(
            dict(item, level="shared_memory") for item in memory if item["code"] != "UNUSED_POINTER"
        )
        if registrations_complete:
            # A scalar-only call or a declared offset result has no object to compare.
            has_memory = (
                memory
                or any(t["kind"] == "pointer" for t in fn["params"])
                or any(code in ("*", "$") for code in signature.codes)
                or (
                    memory_check is not check_declared_memory
                    and fn.get("result", {}).get("kind") == "pointer"
                )
            )
            imp["shared_memory"] = status(memory) if has_memory else "not_applicable"
    if not registrations_complete:
        provider = {
            "module": row.get("module", imp["module"]),
            "field": row.get("field", imp["field"]),
            "table": row.get("table"),
            "wrapper": (row.get("function") or {}).get("name"),
            "location": row.get("location"),
        }
        imp["candidate_provider"] = provider
        imp["records"] = []  # Candidate comparisons cannot establish coverage.
        for issue in issues:
            issue["candidate_provider"] = provider
            issue["candidate_status"] = issue["status"]
            issue["status"] = "unverified"
            issue["message"] = (
                f"Known provider {provider['module']}.{provider['field']} "
                f"in {provider['table']} ({provider['wrapper']}) may be overridden. "
                + issue["message"]
            )
    return issues


def _guest(database, wasm, target, rows, headers=(), *, implementation=False):
    imports = [i for i in read_imports(wasm) if i["kind"] == "function"]
    guest = read_units(database, "guest", target, implementation=implementation)
    linked = [resolve_alternatives(imp, rows) for imp in imports]
    candidates = [
        find_candidates(imp, guest, options[0] if len(options) == 1 else None)
        for imp, options in zip(imports, linked)
    ]
    shared = header_records(guest, headers)
    measured = Measurements((pair for group in candidates for pair in group), shared)
    coverage = {"imports": len(imports), "guest_records_probed": measured.count}
    declarations = []
    for imp, group in zip(imports, candidates):
        declaration = resolve_declaration([(fn, measured.unit(unit)) for fn, unit in group])
        if declaration[0] is None:
            imp["declaration_error"] = declaration_message(group)
        declarations.append(declaration)
    headers = [(key, measured.unit(unit)) for key, unit in shared]
    return GuestModule(imports, linked, declarations, coverage, headers)


def _count_statuses(entries):
    states = STATUSES + (("stated",) if any(e["status"] == "stated" for e in entries) else ())
    return {state: sum(e["status"] == state for e in entries) for state in states}


def _verdict(row, issues):
    verdict = status(issues)
    statement = row and row.get("registration_statement")
    if not statement:
        return {"status": verdict}
    return {
        "status": "stated" if verdict == "verified" else verdict,
        "registration_statement": statement,
    }


def _check_alternatives(imp, options, declaration, complete, scalar_enums, memory_check):
    """Check guest lowering once and preserve every provider's measured evidence."""
    complete = complete and all(options) and independent_paths(options)
    # Missing on one path is not proof of absence on every path.
    guest_issues = _check_guest(imp, declaration, complete)
    issues = list(guest_issues)
    alternatives = []
    for row in options:
        if not row:
            continue
        detail = dict(imp, table=row["table"], location=row["location"])
        found = _check_provider(detail, row, declaration, complete, scalar_enums, memory_check)
        _levels(detail, guest_issues + found)
        detail.update(_verdict(row, found))
        alternatives.append(detail)
        issues.extend(
            dict(f, alternative_table=row["table"], location=row["location"]) for f in found
        )
    imp["alternatives"] = alternatives
    _levels(imp, issues)
    if complete and alternatives:
        states = {option["shared_memory"] for option in alternatives}
        imp["shared_memory"] = next(
            (s for s in reversed(STATUSES) if s in states), "not_applicable"
        )
    for key in ("records", "scalar_enums"):
        if any(key in option for option in alternatives):
            imp[key] = [item for option in alternatives for item in option.get(key, [])]
    verdict = status(issues)
    imp["status"] = "stated" if verdict == "verified" else verdict
    return issues


def _check_module(prepared, native_findings, provider_count, measured, scalar_enums, memory_check):
    imports, linked, declarations, coverage, _ = prepared
    findings = list(native_findings)
    coverage["providers"] = provider_count
    policy = {"FEATURE_CONFIG", "REGISTRATION_UNUSED", "REGISTRATION_INVALID"}
    gaps = [f for f in native_findings if f["code"] not in policy]
    if not imports:
        findings.append(finding("unverified", "NO_COVERAGE", "no function imports"))
    for imp, options, declaration in zip(imports, linked, declarations):
        options = [
            dict(row, unit=measured.unit(row["unit"])) if row and row["unit"] else row
            for row in options
        ]
        registrations_complete = provider_count > 0 and all(
            f.get("registration_module") is not None and f["registration_module"] != imp["module"]
            for f in gaps
        )
        row = options[0]
        if len(options) == 1:
            issues = _check_import(
                imp,
                row,
                declaration,
                registrations_complete,
                scalar_enums,
                memory_check=memory_check,
            )
            imp.update(_verdict(row, issues))
        else:
            issues = _check_alternatives(
                imp, options, declaration, registrations_complete, scalar_enums, memory_check
            )
        findings.extend(
            dict(
                f,
                module=imp["module"],
                field=imp["field"],
                location=f.get("location", row["location"] if row else ""),
            )
            for f in issues
        )
    coverage["records_checked"] = sum(len(i.get("records", [])) for i in imports)
    if scalar_enums:
        coverage["scalar_enums_checked"] = sum(len(i.get("scalar_enums", [])) for i in imports)
    coverage.update(_count_statuses(imports))
    return summarize(findings, coverage, imports=imports)


def _lint(rows, findings):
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
                **_verdict(row, issues),
                table=row["table"],
                signature=row["signature"],
                mode=row["mode"],
                wrapper=(row["function"] or {}).get("name"),
            )
        )
        findings.extend(dict(f, **identity) for f in issues)
    coverage = {"providers": len(rows), **_count_statuses(entries)}
    return summarize(findings, coverage, providers=entries)


def _check(args, guest_db, targets, rows, findings):
    memory_check = check_declared_memory
    if args.implementation:
        from .checks.implementation import check_memory

        memory_check = check_memory

    # Resolve all apps first so each native source needs only one probe batch.
    reports, prepared, needed = [], [], {}
    for wasm, target in zip(args.wasm, targets):
        report = {"wasm": wasm, "guest_target": target}
        reports.append(report)
        try:
            module = _guest(guest_db, wasm, target, rows, implementation=args.implementation)
        except INPUT_ERRORS as exc:
            report.update(input_error(exc))
            continue
        prepared.append((report, module))
        needed.update((id(row), row) for row in module.rows())

    measure_wrappers(needed.values())
    functions = ((r["function"], r["unit"]) for r in needed.values() if r["mode"] != "raw")
    measured = Measurements(functions, native=True, implementation=args.implementation)
    for report, module in prepared:
        module.coverage["native_records_probed"] = (
            measured.count if len(reports) == 1 else measured.count_for(module.rows())
        )
        report.update(
            _check_module(
                module, findings, len(rows), measured, args.check_scalar_enums, memory_check
            )
        )
    if len(reports) == 1:
        return reports[0]
    coverage = {
        "providers": len(rows),
        "modules": len(reports),
        "native_records_probed": measured.count,
    }
    return summarize([], coverage, modules=reports)


def _native(database, args, *, implementation=False):
    rules, invalid = [], None
    if path := getattr(args, "registration_statements", None):
        try:
            rules = read_statements(path)
        except (ValueError, OSError, RecursionError) as exc:
            invalid = finding("unverified", "REGISTRATION_INVALID", str(exc))
    units = read_units(
        database, "native", args.native_target, args.native_path_map, implementation=implementation
    )
    rows, findings = providers(units, rules, implementation=implementation)
    if invalid:
        findings.append(invalid)
    if not rows:
        findings.append(finding("unverified", "NO_COVERAGE", "no static native providers"))
    return rows, findings


def _audit(args):
    if getattr(args, "strict_toolchain", False) and not getattr(args, "baseline", None):
        raise ValueError("--strict-toolchain requires --baseline")
    database = Path(args.native_db)
    if database.is_dir():
        database /= "compile_commands.json"
    if args.command == "lint":
        return _lint(*_native(database, args))

    if args.command == "layout" and len(args.wasm) != 1:
        raise ValueError("layout requires exactly one --wasm")
    targets = args.guest_target or [None]
    if len(args.wasm) != len(targets):
        raise ValueError("supply one --guest-target per --wasm for multiple apps")
    guest_db = args.guest_db or database.with_name("guest_commands.json")
    if args.command == "layout":
        guest = _guest(guest_db, args.wasm[0], targets[0], [], args.shared_header)
        return check_layout(args, guest)
    rows, findings = _native(database, args, implementation=args.implementation)
    result = _check(args, guest_db, targets, rows, findings)
    statements = [r["registration_statement"] for r in rows if r.get("registration_statement")]
    if statements:
        result["stated_registrations"] = list({id(s): s for s in statements}.values())
    return result


def run(args):
    """Run one CLI invocation with a scoped process time limit."""
    with timeout_scope(getattr(args, "timeout", None)), identity_scope():
        try:
            timeout()
            with replay_scope(getattr(args, "replay_keep", ()), getattr(args, "replay_drop", ())):
                result = _audit(args)
        except INPUT_ERRORS as exc:
            result = input_error(exc)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            result = summarize([finding("unverified", "INTERNAL_ERROR", message)], {})
        compilers = compiler_identities()
        toolchain = toolchain_identity()
    if args.command == "check" and len(getattr(args, "wasm", [])) > 1 and "modules" not in result:
        targets = args.guest_target or []
        reports = []
        for index, wasm in enumerate(args.wasm):
            report = summarize([dict(f) for f in result["findings"]], {})
            report.update(wasm=wasm, guest_target=targets[index] if index < len(targets) else None)
            reports.append(report)
        result = summarize(result["findings"], {"modules": len(reports)}, modules=reports)
    if args.command in ("check", "layout") and len(args.wasm) == 1:
        result.update(wasm=args.wasm[0], guest_target=(args.guest_target or [None])[0])
    if args.command == "check":
        result["scope"] = "implementation" if args.implementation else "interface"
        for module in result.get("modules", []):
            module["scope"] = result["scope"]
    else:
        result["scope"] = args.command
    if args.command == "lint":
        result.setdefault("providers", [])
    result["compilers"] = compilers
    result["toolchain"] = toolchain
    if args.waivers:
        apply_waivers(result, args.waivers)
    if path := getattr(args, "baseline", None):
        apply_baseline(result, path, strict_toolchain=getattr(args, "strict_toolchain", False))
    return result
