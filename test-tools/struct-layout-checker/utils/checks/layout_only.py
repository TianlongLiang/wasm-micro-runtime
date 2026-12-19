"""Compare guest-selected records without discovering native registrations."""

from ..compiler.batches import measure_portable, native_sources
from ..compiler.layouts import roots
from ..reporting.findings import finding, status, summarize
from .compare import compare_record
from .signatures import check_lowering


def check_layout(args, guest):
    imports, declarations = guest.imports, guest.declarations
    headers, coverage = guest.shared, guest.coverage
    portable, coverage["native_records_probed"] = measure_portable(
        declarations, headers, native_sources(args)
    )

    def compare(unit, key, path, checked):
        guest = {r["id"]: r for r in unit["records"]}
        native = portable[unit["source"], key]
        return compare_record(
            guest[key],
            native[key],
            path,
            guest_records=guest,
            native_records=native,
            checked=checked,
        )

    findings = []
    for imp, (fn, unit) in zip(imports, declarations):
        issues = []
        imp["records"] = []
        if not fn:
            issues.append(finding("unverified", "GUEST_DECLARATION", imp["declaration_error"]))
        elif roots(fn):
            issues.extend(check_lowering(fn, imp))
            for index, param in enumerate(fn["params"]):
                key = param.get("pointee", {}).get("record")
                if not key:
                    continue
                issues.extend(compare(unit, key, f"param[{index}]", imp["records"]))
        imp["status"] = status(issues) if imp["records"] or issues else "skipped"
        findings.extend(dict(f, module=imp["module"], field=imp["field"]) for f in issues)
    coverage["records_checked"] = sum(len(i["records"]) for i in imports)
    shared = []
    for key, unit in headers:
        record = next(r for r in unit["records"] if r["id"] == key)
        findings.extend(compare(unit, key, record["name"], shared))
    if headers:
        coverage["header_records_checked"] = len(shared)
    if (
        not coverage["records_checked"]
        and not shared
        and not any(f["code"] == "LAYOUT_POINTER" for f in findings)
    ):
        findings.append(
            finding("unverified", "NO_COVERAGE", "no complete shared record comparisons")
        )
    return summarize(findings, coverage, imports=imports, shared_records=shared)
