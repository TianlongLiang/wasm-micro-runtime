"""Optional Linux configurations exercise real feature-controlled tables."""
import json
import os
from pathlib import Path

import pytest

from fixtures.optional_profiles import prepare, FEATURES


@pytest.mark.parametrize("name", list(FEATURES))
def test_optional_feature_inventory(tmp_path, name):
    # CI retains this tested report instead of extracting each profile again.
    output = Path(os.environ["WAMR_API_REPORTS"]) / "optional" if os.environ.get("WAMR_API_REPORTS") else tmp_path
    report = prepare(name, cc=os.environ.get("WAMR_NATIVE_CC"), output=output)
    assert report["profile"] == "linux-optional-" + name
    assert report["mode"] == "native_reporting"
    if name == "wasi-nn" and not os.environ.get("ONNXRUNTIME_ROOT"):
        assert report["availability"] == "unavailable"
        assert report["discovered_rows"] == 0
        assert not report["inventory_agrees"]
        return
    assert report["availability"] == "available"
    if name == "wasi-nn":
        assert report["backend"]["name"] == "onnxruntime"
        assert report["backend"]["root"] == str(Path(os.environ["ONNXRUNTIME_ROOT"]).resolve())
        assert len(report["inventory"]) == 7
    assert report["discovered_rows"] > 0
    assert report["resolved_rows"] == report["discovered_rows"]
    assert report["inventory"] == sorted(set(report["inventory"]))
    assert report["inventory_agrees"]
    assert report["guest_checks"] == "unverified"
    assert not any(f["code"] in ("PROVIDER_MAPPING", "GETTER_UNRESOLVED", "INVENTORY")
                   for f in report["findings"])
    assert json.loads((output / name / "report.json").read_text()) == report


def test_wasi_nn_absent_dependency_is_visible(tmp_path, monkeypatch):
    monkeypatch.delenv("ONNXRUNTIME_ROOT", raising=False)
    report = prepare("wasi-nn", output=tmp_path)
    assert report["availability"] == "unavailable"
    assert report["wrapper_status"] == "unverified"
    assert report["guest_checks"] == "unverified"
    assert any(f["code"] == "DEPENDENCY_UNAVAILABLE" for f in report["findings"])
    assert not report["inventory_agrees"]


def test_wasi_nn_invalid_dependency_is_visible(tmp_path, monkeypatch):
    monkeypatch.setenv("ONNXRUNTIME_ROOT", str(tmp_path / "missing-sdk"))
    assert prepare("wasi-nn", output=tmp_path)["availability"] == "unavailable"
