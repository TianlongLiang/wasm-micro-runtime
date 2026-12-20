"""Version provenance and strict baseline policy work through the CLI."""

import json

import pytest

from .cli_helpers import build_sample, invoke


@pytest.mark.parametrize("mode", ["lint", "check", "layout"])
def test_toolchain_report_roundtrip_and_explicit_strict_policy(tmp_path, mode):
    build_sample(tmp_path, "wrapper" if mode != "layout" else "short")
    args = ["--native-source", "native.c"] if mode == "layout" else []
    original = invoke(tmp_path, mode, *args)
    assert original["toolchain"]["checker"]["version"].startswith("sha256:")
    assert original["toolchain"]["extractors"]
    assert all(item["build"].startswith("sha256:") for item in original["toolchain"]["extractors"])
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(original))
    same = invoke(tmp_path, mode, *args, "--baseline", path, "--strict-toolchain")
    assert same["exit_code"] == 0, same
    assert not same["baseline"].get("toolchain_notes")
    original["toolchain"]["checker"]["version"] = "older-checker"
    path.write_text(json.dumps(original))
    advisory = invoke(tmp_path, mode, *args, "--baseline", path)
    assert advisory["exit_code"] == 0
    assert len(advisory["baseline"]["toolchain_notes"]) == 1
    strict = invoke(tmp_path, mode, *args, "--baseline", path, "--strict-toolchain")
    assert strict["exit_code"] == 2
    assert any(f["code"] == "TOOLCHAIN_CHANGED" for f in strict["findings"])


def test_strict_toolchain_requires_baseline_before_running_compilers(tmp_path):
    driver = tmp_path / "compiler"
    driver.write_text("#!/bin/sh\ntouch was-run\nexit 1\n")
    driver.chmod(0o755)
    (tmp_path / "native.c").write_text("int value;\n")
    (tmp_path / "compile_commands.json").write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": "native.c",
                    "arguments": [str(driver), "-c", "native.c"],
                }
            ]
        )
    )
    report = invoke(tmp_path, "lint", "--strict-toolchain")
    assert report["exit_code"] == 2
    assert report["findings"][0]["code"] == "INPUT"
    assert "requires --baseline" in report["findings"][0]["message"]
    assert not (tmp_path / "was-run").exists()
    assert report["compilers"] == {"native": [], "guest": []}
    assert report["toolchain"]["extractors"] == []
