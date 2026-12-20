"""Baseline tool provenance is advisory, with an optional strict policy."""

import copy
import json

import pytest

from utils.reporting.baseline import apply_baseline
from utils.reporting.findings import summarize, finding
from utils.reporting.render import render


def report():
    return summarize(
        [],
        {},
        compilers={
            "native": [
                {
                    "version": "Compiler 4",
                    "targets": ["ilp32"],
                    "executable": "/old/cc",
                    "mapped": False,
                }
            ],
            "guest": [],
        },
        toolchain={
            "checker": {"version": "sha256:abc"},
            "extractors": [{"build": "sha256:def", "executable": "/old/extractor"}],
        },
    )


@pytest.mark.parametrize("change", ["compiler", "checker", "extractor", "missing"])
@pytest.mark.parametrize("strict", [False, True])
def test_toolchain_drift_is_one_note_or_strict_failure(tmp_path, capsys, change, strict):
    previous = report()
    current = copy.deepcopy(previous)
    if change == "compiler":
        current["compilers"]["native"][0]["version"] = "Compiler 5"
    elif change == "checker":
        current["toolchain"]["checker"]["version"] = "sha256:new"
    elif change == "extractor":
        current["toolchain"]["extractors"][0]["build"] = "sha256:new"
    else:
        previous.pop("toolchain")
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(previous))
    apply_baseline(current, path, strict_toolchain=strict)
    assert current["exit_code"] == (2 if strict else 0)
    assert len(current["baseline"]["toolchain_notes"]) == 1
    if strict:
        assert any(f["code"] == "TOOLCHAIN_CHANGED" for f in current["findings"])
    render(current, "text")
    assert capsys.readouterr().out.count("NOTE ") == 1


def test_toolchain_comparison_ignores_installation_paths_and_order(tmp_path):
    previous = report()
    current = copy.deepcopy(previous)
    current["compilers"]["native"][0]["executable"] = "/moved/cc"
    current["toolchain"]["extractors"][0]["executable"] = "/moved/extractor"
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(previous))
    apply_baseline(current, path)
    assert current["exit_code"] == 0
    assert not current["baseline"].get("toolchain_notes")


def test_toolchain_strict_failure_preserves_mismatch_precedence(tmp_path):
    previous = report()
    current = report()
    current["toolchain"]["checker"]["version"] = "sha256:new"
    current["findings"] = [finding("mismatch", "LAYOUT", "different bytes")]
    current["exit_code"] = 1
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(previous))
    apply_baseline(current, path, strict_toolchain=True)
    assert current["exit_code"] == 1
