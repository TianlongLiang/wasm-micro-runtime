"""Gate new or changed findings against a reviewed version 1 JSON report."""

import json
import re
from collections import Counter, defaultdict
from copy import deepcopy

from .findings import finding
from .review_file import read_review_file

_ALWAYS_ACTIVE = {
    "INPUT",
    "INTERNAL_ERROR",
    "NO_COVERAGE",
    "BASELINE_INVALID",
    "BASELINE_PROVIDER_LOST",
    "TOOLCHAIN_CHANGED",
    "WAIVER_INVALID",
    "WAIVER_UNUSED",
    "REGISTRATION_INVALID",
    "REGISTRATION_UNUSED",
}
_IGNORED = {
    "baseline_status",
    "level",  # Presentation metadata added to existing version 1 findings.
    "provider_index",
    "order",
    "location",
    "guest_location",
    "native_location",
}
# Keep the source basename in diagnostics, including lists of locations.
_POSITION = re.compile(
    r"(?<![\w./\\])(?:(?:(?:[A-Za-z]:)?[/\\]|[\w.+-]+[/\\])"
    r"(?:[^:/\\,\n()]*[/\\])*)?(?P<file>[\w.+-]+):\d+:\d+\b"
)
_EMPTY = {"findings": []}


def _scope(report):
    # Earlier check reports included wrapper-body analysis and omitted scope.
    scope = report.get("scope", "check")
    if scope == "check":
        return "implementation"
    if scope not in {"interface", "implementation", "lint", "layout"}:
        raise ValueError("unsupported baseline scope")
    return scope


def _validate(report):
    if (
        not isinstance(report, dict)
        or type(report.get("version")) is not int
        or report["version"] != 1
        or type(report.get("exit_code")) is not int
        or report["exit_code"] not in (0, 1, 2)
        or not isinstance(report.get("findings"), list)
        or not isinstance(report.get("coverage"), dict)
        or not isinstance(report.get("imports"), list)
    ):
        raise ValueError("baseline must be a version 1 checker report")
    _scope(report)
    for item in report["findings"]:
        if (
            not isinstance(item, dict)
            or item.get("status") not in {"verified", "warning", "unverified", "mismatch"}
            or not all(isinstance(item.get(k), str) for k in ("code", "path", "message"))
            or not item["code"]
            or any(k in item and not isinstance(item[k], str) for k in ("module", "field"))
        ):
            raise ValueError("invalid finding in baseline report")
    if "modules" in report:
        if not isinstance(report["modules"], list):
            raise ValueError("baseline modules must be an array")
        for module in report["modules"]:
            _validate(module)
            if "modules" in module:
                raise ValueError("nested baseline modules are unsupported")
        _apps(report)


def _app(report):
    wasm, target = report.get("wasm"), report.get("guest_target")
    if not isinstance(wasm, str) or target is not None and not isinstance(target, str):
        raise ValueError("each baseline app needs a wasm path and optional guest target")
    return wasm, target


def _apps(report):
    if "wasm" in report:
        if "modules" in report:
            raise ValueError("a baseline cannot be both an app and a collection")
        return {_app(report): report}
    apps = {}
    for module in report.get("modules", []):
        key = _app(module)
        if key in apps:
            raise ValueError("duplicate app in baseline report")
        apps[key] = module
    return apps


def _signature(item):
    # Strip positions only in diagnostic fields. A C member named "location"
    # or "order" in the measured evidence must still affect the gate.
    normalized = {k: v for k, v in item.items() if k not in _IGNORED}
    normalized["message"] = _POSITION.sub(r"\g<file>", item["message"])
    if isinstance(provider := item.get("candidate_provider"), dict):
        normalized["candidate_provider"] = {k: v for k, v in provider.items() if k != "location"}
    if "also_affects" in normalized:
        normalized["also_affects"] = sorted(normalized["also_affects"])
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _key(item):
    return tuple(item.get(k) for k in ("module", "field", "code", "path"))


def _gate(items):
    states = {item["status"] for item in items}
    return 1 if "mismatch" in states else 2 if states & {"unverified", "warning"} else 0


def _compare(current, previous):
    groups = defaultdict(list)
    for item in previous["findings"]:
        groups[_key(item)].append(item)
    counts = dict(new=0, changed=0, unchanged=0, resolved=0)
    unmatched = []
    for item in current["findings"]:
        group = groups[_key(item)]
        signature = _signature(item)
        exact = next((i for i, old in enumerate(group) if _signature(old) == signature), None)
        if exact is None:
            unmatched.append(item)
        else:
            group.pop(exact)
            item["baseline_status"] = "unchanged"
            counts["unchanged"] += 1
    # Match exact copies first, so duplicate findings cannot steal each other's
    # old evidence when one duplicate changes and another stays identical.
    for item in unmatched:
        group = groups[_key(item)]
        state = "changed" if group else "new"
        if group:
            group.pop(0)
        item["baseline_status"] = state
        counts[state] += 1
    resolved = [deepcopy(item) for group in groups.values() for item in group]
    counts["resolved"] = len(resolved)
    current["baseline"] = dict(
        original_exit_code=current["exit_code"],
        **counts,
        resolved_findings=resolved,
    )
    active = [
        item
        for item in current["findings"]
        if item["baseline_status"] != "unchanged" or item["code"] in _ALWAYS_ACTIVE
    ]
    current["exit_code"] = _gate(active)


def _provider_counts(report):
    providers = report.get("providers", [])
    if not isinstance(providers, list) or any(
        not isinstance(row, dict)
        or not all(isinstance(row.get(key), str) for key in ("module", "field"))
        for row in providers
    ):
        raise ValueError("invalid provider list in lint baseline")
    return Counter((row["module"], row["field"]) for row in providers)


def _lost_providers(current, previous):
    lost = _provider_counts(previous) - _provider_counts(current)
    return [
        finding(
            "unverified",
            "BASELINE_PROVIDER_LOST",
            f"{count} previously reported registration(s) absent from lint coverage",
            module=module,
            field=field,
        )
        for (module, field), count in sorted(lost.items())
    ]


def _toolchain_signature(report):
    tools = report.get("toolchain")
    compilers = report.get("compilers")
    if not isinstance(tools, dict) or not isinstance(compilers, dict):
        return None
    checker = tools.get("checker")
    extractors = tools.get("extractors")
    if (
        not isinstance(checker, dict)
        or not isinstance(checker.get("version"), str)
        or not checker["version"]
        or not isinstance(extractors, list)
    ):
        return None
    builds = set()
    for item in extractors:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("build"), str)
            or not item["build"]
        ):
            return None
        builds.add(item["build"])
    versions = []
    for side in ("native", "guest"):
        drivers = compilers.get(side)
        if not isinstance(drivers, list):
            return None
        releases = set()
        for driver in drivers:
            if (
                not isinstance(driver, dict)
                or not isinstance(driver.get("version"), str)
                or not driver["version"]
            ):
                return None
            targets = driver.get("targets")
            if not isinstance(targets, list) or any(not isinstance(t, str) for t in targets):
                return None
            releases.add((driver["version"], tuple(sorted(set(targets)))))
        versions.append(tuple(sorted(releases)))
    return checker["version"], tuple(sorted(builds)), tuple(versions)


def _toolchain_note(current, previous, strict):
    # Synthetic reports predating provenance can still be compared directly.
    # Real invocations always attach their toolchain and compiler metadata.
    if not any(
        key in report for report in (current, previous) for key in ("toolchain", "compilers")
    ):
        return
    now, old = _toolchain_signature(current), _toolchain_signature(previous)
    if now is not None and now == old:
        return
    message = (
        "Baseline toolchain metadata is missing or incomplete"
        if now is None or old is None
        else "Baseline compiler version, checker version or extractor build differs"
    )
    current["baseline"]["toolchain_notes"] = [message]
    if strict:
        current["findings"].append(
            dict(finding("unverified", "TOOLCHAIN_CHANGED", message), baseline_status="new")
        )
        current["baseline"]["new"] += 1
        current["exit_code"] = 1 if current["exit_code"] == 1 else 2


def apply_baseline(report, path, strict_toolchain=False):
    """Preserve evidence and replace exit policy with strict regression gating."""
    try:
        previous = read_review_file(path)
        _validate(previous)
        # Resolved findings are copied from the baseline, including removed apps.
        for old in [previous, *previous.get("modules", [])]:
            for item in old["findings"]:
                if item.get("level") == "shared_memory":
                    item["level"] = "data_layout"
        _validate(report)
        if _scope(report) != _scope(previous):
            raise ValueError("baseline scope differs from the current report")
        lost = _lost_providers(report, previous) if _scope(report) == "lint" else []
        apps, old_apps = _apps(report), _apps(previous)
        for parent, children in ((report, apps), (previous, old_apps)):
            if any(_scope(app) != _scope(parent) for app in children.values()):
                raise ValueError("baseline app scope differs from the current report")
        # Validate fingerprints before changing any current report.
        for item in [report, previous, *apps.values(), *old_apps.values()]:
            for issue in item["findings"]:
                _signature(issue)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        report["findings"].append(finding("unverified", "BASELINE_INVALID", str(exc)))
        report["baseline"] = dict(original_exit_code=report["exit_code"], invalid=True)
        report["exit_code"] = 2
        return
    report["findings"].extend(lost)
    # The CLI flattens a single app into the root report. Adding or removing
    # a second app must not move the first app into a different comparison.
    if "wasm" not in report:
        _compare(report, previous if "wasm" not in previous else _EMPTY)
    for key, app in apps.items():
        _compare(app, old_apps.get(key, _EMPTY))

    baseline = report["baseline"]
    if "modules" in report:
        codes = {report["exit_code"], *(app["exit_code"] for app in apps.values())}
        report["exit_code"] = 1 if 1 in codes else 2 if 2 in codes else 0
        for key in ("new", "changed", "unchanged"):
            baseline[key] += sum(app["baseline"][key] for app in apps.values())
    for key, old in old_apps.items():
        if key not in apps:
            resolved = old["findings"]
        elif apps[key] is report:
            continue
        else:
            resolved = apps[key]["baseline"]["resolved_findings"]
        baseline["resolved_findings"].extend(
            dict(issue, wasm=key[0], guest_target=key[1]) for issue in resolved
        )
    baseline["resolved"] = len(baseline["resolved_findings"])

    _toolchain_note(report, previous, strict_toolchain)
