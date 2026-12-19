"""Apply explicit exceptions to import findings and detect stale rules."""

import json
from pathlib import Path

from .findings import exit_code, finding, status


def _unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key in waiver JSON")
    return obj


def _identity(value, number):
    if isinstance(value, str) and value.count(".") == 1:
        return tuple(value.split("."))
    if (
        isinstance(value, dict)
        and set(value) == {"module", "field"}
        and all(isinstance(part, str) for part in value.values())
    ):
        return value["module"], value["field"]
    raise ValueError(
        f"invalid waiver {number}: use module.field or an import object "
        "with separate module and field names"
    )


def _rules(path):
    entries = json.loads(Path(path).read_text(), object_pairs_hook=_unique_keys)
    if not isinstance(entries, list):
        raise ValueError("waivers must be a JSON array")
    rules = {}
    for number, entry in enumerate(entries, 1):
        if (
            not isinstance(entry, dict)
            or set(entry) != {"import", "code", "path", "reason"}
            or not all(isinstance(entry[k], str) for k in ("code", "path", "reason"))
            or not all(entry[k].strip() for k in ("code", "reason"))
        ):
            raise ValueError(f"invalid waiver {number}: expected import, code, path and reason")
        key = _identity(entry["import"], number), entry["code"], entry["path"]
        if key in rules:
            raise ValueError(f"duplicate waiver {number} for {key}")
        rules[key] = entry["reason"]
    return rules


def apply_waivers(result, path):
    """Apply exact exceptions and validate their use across the whole invocation."""
    reports = result.get("modules", [result])
    try:
        rules = _rules(path)
    except (OSError, ValueError, RecursionError) as exc:
        rules = {}
        result["findings"].append(finding("unverified", "WAIVER_INVALID", str(exc)))
    used = set()
    for report in reports:
        active, waived = [], []
        for item in report["findings"]:
            name = item.get("module"), item.get("field")
            key = name, item["code"], item["path"]
            if (
                item["status"] in ("unverified", "warning")
                and key in rules
                and "module" in item
                and "field" in item
            ):
                used.add(key)
                waived.append(dict(item, reason=rules[key]))
            else:
                active.append(item)
        report.update(findings=active, waived=waived)
        entries = report.get("providers", report.get("imports", []))
        for imp in entries:

            def matches(item):
                if "provider_index" in imp:
                    return item.get("provider_index") == imp["provider_index"]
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
                    coverage[state] = sum(i["status"] == state for i in entries)
    for (module, field), code, field_path in sorted(rules.keys() - used):
        result["findings"].append(
            finding(
                "unverified",
                "WAIVER_UNUSED",
                f"no eligible finding for {module}.{field} {code}",
                field_path,
            )
        )
    for report in reports:
        report["exit_code"] = exit_code(report["findings"])
    if "modules" in result:
        result["exit_code"] = exit_code(result["findings"], reports)
