"""A baseline changes the gate without discarding current evidence."""

import copy
import json

import pytest

from utils.reporting.baseline import apply_baseline
from utils.reporting.findings import finding, summarize


def report(*issues, **kwargs):
    return summarize(list(issues), {}, **kwargs)


def apply(tmp_path, current, previous):
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(previous))
    apply_baseline(current, path)
    return current


def issue(status="mismatch", code="LAYOUT", message="guest=4 native=8", **extra):
    return finding(status, code, message, "param[0].size", module="port", field="read", **extra)


def test_unchanged_findings_keep_verdicts_but_do_not_fail(tmp_path):
    current = report(issue(), imports=[dict(module="port", field="read", status="mismatch")])
    previous = copy.deepcopy(current)
    apply(tmp_path, current, previous)
    assert current["exit_code"] == 0
    assert current["findings"][0]["status"] == "mismatch"
    assert current["imports"][0]["status"] == "mismatch"
    assert current["findings"][0]["baseline_status"] == "unchanged"
    assert current["baseline"] == dict(
        original_exit_code=1, new=0, changed=0, unchanged=1, resolved=0, resolved_findings=[]
    )


@pytest.mark.parametrize("status,code", [("mismatch", 1), ("unverified", 2), ("warning", 2)])
@pytest.mark.parametrize("change", ["message", "expected", "status"])
def test_changed_evidence_fails_according_to_its_current_status(tmp_path, status, code, change):
    old = issue()
    new = issue(status=status)
    if change == "message":
        new["message"] = "guest=4 native=12"
    elif change == "expected":
        new["expected"] = 12
    else:
        old["status"] = "warning" if status != "warning" else "unverified"
    current = apply(tmp_path, report(new), report(old))
    assert current["exit_code"] == code
    assert current["baseline"]["changed"] == 1


def test_exact_duplicate_matches_precede_changed_matches(tmp_path):
    current = report(issue(message="changed"), issue())
    apply(tmp_path, current, report(issue(), issue(message="other")))
    assert [f["baseline_status"] for f in current["findings"]] == ["changed", "unchanged"]
    assert current["baseline"]["changed"] == current["baseline"]["unchanged"] == 1
    assert current["exit_code"] == 1


def test_duplicate_count_and_resolution_are_preserved(tmp_path):
    current = apply(tmp_path, report(issue(), issue()), report(issue()))
    assert [f["baseline_status"] for f in current["findings"]] == ["unchanged", "new"]
    assert current["exit_code"] == 1
    fixed = apply(tmp_path, report(), report(issue(), issue()))
    assert fixed["exit_code"] == 0
    assert fixed["baseline"]["resolved"] == 2
    assert len(fixed["baseline"]["resolved_findings"]) == 2


def test_lint_provider_reordering_and_indices_do_not_fail(tmp_path):
    current = report(issue(provider_index=2, order=5), scope="lint")
    previous = report(issue(provider_index=7, order=0), scope="lint")
    apply(tmp_path, current, previous)
    assert current["exit_code"] == 0
    assert current["findings"][0]["provider_index"] == 2


@pytest.mark.parametrize(
    "code",
    [
        "INPUT",
        "INTERNAL_ERROR",
        "NO_COVERAGE",
        "WAIVER_INVALID",
        "WAIVER_UNUSED",
        "REGISTRATION_INVALID",
        "REGISTRATION_UNUSED",
        "BASELINE_INVALID",
    ],
)
def test_operational_and_review_errors_never_disappear_into_a_baseline(tmp_path, code):
    current = report(issue(status="unverified", code=code))
    apply(tmp_path, current, copy.deepcopy(current))
    assert current["exit_code"] == 2
    assert current["findings"][0]["baseline_status"] == "unchanged"


def test_multimodule_comparison_matches_app_identity_and_sums_counts(tmp_path):
    first = report(issue(), wasm="first.wasm", guest_target="one")
    second = report(issue(status="unverified"), wasm="second.wasm", guest_target="two")
    previous = report(modules=[first, second])
    current = copy.deepcopy(previous)
    current["modules"].reverse()
    current["modules"][0]["findings"][0]["message"] = "changed"
    apply(tmp_path, current, previous)
    assert current["exit_code"] == 2
    assert [m["exit_code"] for m in current["modules"]] == [2, 0]
    assert current["baseline"]["unchanged"] == 1
    assert current["baseline"]["changed"] == 1
    assert [m["baseline"]["original_exit_code"] for m in current["modules"]] == [2, 1]


@pytest.mark.parametrize("change", ["scope", "app", "target", "missing-app", "duplicate-app"])
def test_incompatible_selection_is_an_input_error(tmp_path, change):
    current = report(modules=[report(issue(), wasm="first.wasm", guest_target="one")])
    previous = copy.deepcopy(current)
    if change == "scope":
        previous["scope"] = "layout"
    elif change == "app":
        previous["modules"][0]["wasm"] = "other.wasm"
    elif change == "target":
        previous["modules"][0]["guest_target"] = "other"
    elif change == "missing-app":
        previous["modules"] = []
    else:
        previous["modules"] *= 2
    apply(tmp_path, current, previous)
    assert current["exit_code"] == 2
    assert current["findings"][-1]["code"] == "BASELINE_INVALID"
    assert "baseline_status" not in current["modules"][0]["findings"][0]


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        "{}",
        '{"version":1,"version":1}',
        '{"version":1,"exit_code":0,"findings":null}',
        '{"version":true,"exit_code":0,"findings":[]}',
        '{"version":1,"exit_code":0,"findings":[{}]}',
        '{"version":1,"exit_code":NaN,"findings":[]}',
    ],
)
def test_malformed_baseline_cannot_hide_findings(tmp_path, text):
    path = tmp_path / "bad.json"
    path.write_text(text)
    current = report(issue())
    apply_baseline(current, path)
    assert current["exit_code"] == 2
    assert current["findings"][0]["status"] == "mismatch"
    assert current["findings"][-1]["code"] == "BASELINE_INVALID"


def test_missing_baseline_reports_invalid(tmp_path):
    current = report(issue())
    apply_baseline(current, tmp_path / "missing.json")
    assert current["exit_code"] == 2
    assert current["findings"][-1]["code"] == "BASELINE_INVALID"


def test_resolved_multiapp_findings_keep_their_app_identity(tmp_path):
    old = report(modules=[report(issue(), wasm="one.wasm", guest_target=None)])
    current = report(modules=[report(wasm="one.wasm", guest_target=None)])
    apply(tmp_path, current, old)
    assert current["exit_code"] == 0
    assert current["baseline"]["resolved"] == 1
    assert current["baseline"]["resolved_findings"][0]["wasm"] == "one.wasm"


def test_nested_data_with_the_name_of_a_bookkeeping_field_remains_significant(tmp_path):
    current = report(issue(actual={"order": 2}))
    previous = report(issue(actual={"order": 1}))
    apply(tmp_path, current, previous)
    assert current["exit_code"] == 1
    assert current["baseline"]["changed"] == 1
