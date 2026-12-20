"""Check paired Wasm inputs, shared native work and per-app failures."""

import json

import pytest

from .cli_helpers import build_guest, build_sample, run_cli


def _multi_app(tmp_path, *, bad_wasm=False, waivers=False, implementation=False):
    build_sample(tmp_path)
    guest_db = tmp_path / "guest_commands.json"
    entries = json.loads(guest_db.read_text())
    entries[0]["output"] = "CMakeFiles/vision.dir/guest.o"
    (tmp_path / "main.wasm").rename(tmp_path / "vision.wasm")
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32", "-fshort-enums")
    entries.extend(json.loads(guest_db.read_text()))
    entries[1]["output"] = "CMakeFiles/sensor.dir/guest.o"
    guest_db.write_text(json.dumps(entries))
    (tmp_path / "main.wasm").rename(tmp_path / "sensor.wasm")
    # Each -c call is a real native measurement. One database should only
    # need one batch for these two apps, even with different guest flags.
    db = tmp_path / "compile_commands.json"
    (host,) = json.loads(db.read_text())
    driver = tmp_path / "driver"
    driver.write_text(
        '#!/bin/sh\necho "$@" >> invocations\nexec "' + host["arguments"][0] + '" "$@"\n'
    )
    driver.chmod(0o755)
    host["arguments"][0] = str(driver)
    db.write_text(json.dumps([host]))
    args = [
        "--wasm",
        "missing.wasm" if bad_wasm else "vision.wasm",
        "--guest-target",
        "vision",
        "--wasm",
        "sensor.wasm",
        "--guest-target",
        "sensor",
    ]
    if waivers:
        (tmp_path / "waivers.json").write_text(
            json.dumps(
                [
                    {
                        "import": "env.absent",
                        "code": "LAYOUT_POINTER",
                        "path": "p",
                        "reason": "unused",
                    }
                ]
            )
        )
        args.extend(["--waivers", "waivers.json"])
    if implementation:
        args.append("--implementation")
    report = run_cli(tmp_path, "check", *args)
    assert report["scope"] == ("implementation" if implementation else "interface")
    assert all(m["scope"] == report["scope"] for m in report["modules"])
    assert report["exit_code"] == 1
    return report


@pytest.mark.parametrize("implementation", [True, False])
def test_multiple_apps_share_one_native_pass(tmp_path, implementation):
    report = _multi_app(tmp_path, implementation=implementation)
    assert report["imports"] == []
    assert report["waived"] == []
    assert all(r["waived"] == [] for r in report["modules"])
    assert all(r["coverage"]["native_records_probed"] == 4 for r in report["modules"])
    assert [(r["guest_target"], r["exit_code"]) for r in report["modules"]] == [
        ("vision", 0),
        ("sensor", 1),
    ]
    assert report["modules"][0]["coverage"]["verified"] == 3
    assert any(f["path"] == "param[0].status" for f in report["modules"][1]["findings"])
    calls = (tmp_path / "invocations").read_text().splitlines()
    assert calls.count("--version") == 1
    assert sum("-c" in line.split() for line in calls) == 1
    assert report["coverage"]["native_records_probed"] == 4


def test_missing_app_does_not_hide_a_mismatch_in_another_app(tmp_path):
    report = _multi_app(tmp_path, bad_wasm=True, waivers=True)
    assert [r["exit_code"] for r in report["modules"]] == [2, 1]
    assert report["modules"][0]["findings"][0]["code"] == "INPUT"
    assert report["modules"][0]["coverage"]["native_records_probed"] == 0
    assert report["findings"][0]["code"] == "WAIVER_UNUSED"


def test_multiple_apps_require_exact_target_pairing(tmp_path):
    report = run_cli(tmp_path, "check", "--wasm", "main.wasm", "--wasm", "main.wasm")
    assert report["exit_code"] == 2
    assert "--guest-target" in report["findings"][0]["message"]


def test_multi_native_error_retains_modules(tmp_path):
    report = run_cli(
        tmp_path,
        "check",
        "--native-db",
        "missing.json",
        "--wasm",
        "a.wasm",
        "--guest-target",
        "a",
        "--wasm",
        "b.wasm",
        "--guest-target",
        "b",
    )
    assert report["exit_code"] == 2
    assert report["version"] == 1
    assert report["imports"] == []
    assert [r["guest_target"] for r in report["modules"]] == ["a", "b"]
    assert all(
        r["exit_code"] == 2 and r["imports"] == [] and r["waived"] == [] for r in report["modules"]
    )


def test_layout_multiple_inputs_reports_layout_rule_first(tmp_path):
    report = run_cli(tmp_path, "layout", "--wasm", "a.wasm", "--wasm", "b.wasm")
    assert report["exit_code"] == 2
    assert "layout requires exactly one --wasm" in report["findings"][0]["message"]
