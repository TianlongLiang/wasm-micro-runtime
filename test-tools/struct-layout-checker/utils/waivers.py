"""Apply explicit exceptions to import findings and detect stale rules."""
import json
from pathlib import Path

from .report import exit_code, finding, status


def _rules(path):
    entries = json.loads(Path(path).read_text())
    if not isinstance(entries, list):
        raise ValueError("waivers must be a JSON array")
    rules = {}
    for number, entry in enumerate(entries, 1):
        if (not isinstance(entry, dict) or set(entry) != {"import", "code", "path", "reason"}
                or not all(isinstance(v, str) for v in entry.values())
                or not all(entry[k].strip() for k in ("import", "code", "reason"))):
            raise ValueError(f"invalid waiver {number}: expected import, code, path and reason")
        key = entry["import"], entry["code"], entry["path"]
        if key in rules:
            raise ValueError(f"duplicate waiver {number} for {key}")
        rules[key] = entry["reason"]
    return rules


def apply_waivers(result, path):
    """Apply exact exceptions and validate their use across the whole invocation."""
    reports = result.get("modules", [result])
    try:
        rules = _rules(path)
    except (OSError, ValueError) as exc:
        rules = {}
        result["findings"].append(finding("unverified", "WAIVER_INVALID", str(exc)))
    used = set()
    for report in reports:
        active, waived = [], []
        for item in report["findings"]:
            name = f"{item.get('module', '')}.{item.get('field', '')}"
            key = name, item["code"], item["path"]
            if (item["status"] in ("unverified", "warning") and key in rules
                    and "module" in item and "field" in item):
                used.add(key)
                waived.append(dict(item, reason=rules[key]))
            else:
                active.append(item)
        report.update(findings=active, waived=waived)
        for imp in report.get("imports", []):
            def matches(item):
                return (item.get("module"), item.get("field")) == (imp["module"], imp["field"])
            if imp["status"] == "unverified" and any(map(matches, waived)):
                remaining = [f for f in active if matches(f)]
                if status(remaining) == "verified":
                    imp["status"] = "waived"
        if waived:
            coverage = report["coverage"]
            coverage["waived_findings"] = len(waived)
            if "unverified" in coverage:
                for state in ("unverified", "waived"):
                    coverage[state] = sum(i["status"] == state for i in report["imports"])
    for name, code, field_path in sorted(rules.keys() - used):
        result["findings"].append(finding("unverified", "WAIVER_UNUSED",
                                              f"no eligible finding for {name} {code}", field_path))
    for report in reports:
        report["exit_code"] = exit_code(report["findings"])
    if "modules" in result:
        result["exit_code"] = exit_code(result["findings"], reports)
