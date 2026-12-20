"""The stored checker report is directly reusable by each command."""

import json

import pytest

from .cli_helpers import build_sample, invoke, run_cli


@pytest.mark.parametrize("mode", ["check", "lint", "layout"])
def test_baseline_roundtrip_preserves_the_full_report(tmp_path, mode):
    build_sample(tmp_path, "wrapper" if mode != "layout" else "short")
    args = ["--native-source", "native.c"] if mode == "layout" else []
    original = invoke(tmp_path, mode, *args)
    assert original["exit_code"] == 1, original
    path = tmp_path / "base.json"
    path.write_text(json.dumps(original))
    check = invoke(tmp_path, mode, *args, "--baseline", path)
    assert check["exit_code"] == 0, check
    assert check["coverage"] == original["coverage"]
    assert check["baseline"]["original_exit_code"] == 1
    assert all(f["baseline_status"] == "unchanged" for f in check["findings"])
    original["findings"][0]["message"] = "previously different evidence"
    path.write_text(json.dumps(original))
    changed = invoke(tmp_path, mode, *args, "--baseline", path)
    assert changed["exit_code"] == 1, changed
    assert changed["baseline"]["changed"] == 1


def test_baseline_compares_after_waivers_and_never_swallows_invalid_rules(tmp_path):
    build_sample(tmp_path, "opaque")
    original = invoke(tmp_path)
    (issue,) = original["findings"]
    path = tmp_path / "known.json"
    path.write_text(json.dumps(original))
    waiver = tmp_path / "waiver.json"
    waiver.write_text(
        json.dumps(
            [
                {
                    "import": f"{issue['module']}.{issue['field']}",
                    "code": issue["code"],
                    "path": issue["path"],
                    "reason": "API accepts untyped data",
                }
            ]
        )
    )
    updated = invoke(tmp_path, "check", "--waivers", waiver, "--baseline", path)
    assert updated["exit_code"] == 0 and updated["baseline"]["resolved"] == 1
    assert updated["waived"]
    waiver.write_text("invalid")
    invalid = invoke(tmp_path, "check", "--waivers", waiver)
    path.write_text(json.dumps(invalid))
    assert invoke(tmp_path, "check", "--waivers", waiver, "--baseline", path)["exit_code"] == 2


def test_baseline_compares_each_application_before_combining_exit_status(tmp_path):
    build_sample(tmp_path, "wrapper")
    (tmp_path / "other.wasm").write_bytes((tmp_path / "main.wasm").read_bytes())
    args = ["--wasm", "main.wasm", "--wasm", "other.wasm"]
    # Use the same C inputs with two explicitly selected guest targets.
    db = tmp_path / "guest_commands.json"
    (entry,) = json.loads(db.read_text())
    db.write_text(
        json.dumps([dict(entry, output=f"CMakeFiles/{name}.dir/app.o") for name in ("one", "two")])
    )
    args.extend(["--guest-target", "one", "--guest-target", "two"])
    original = run_cli(tmp_path, "check", *args)
    assert original["exit_code"] == 1
    path = tmp_path / "saved.json"
    path.write_text(json.dumps(original))
    current = run_cli(tmp_path, "check", *args, "--baseline", path)
    assert current["exit_code"] == 0
    assert [m["baseline"]["original_exit_code"] for m in current["modules"]] == [1, 1]
    original["modules"][1]["findings"].clear()
    path.write_text(json.dumps(original))
    current = run_cli(tmp_path, "check", *args, "--baseline", path)
    assert [m["exit_code"] for m in current["modules"]] == [0, 1]
    assert current["baseline"]["new"] > 0


def test_lint_baseline_detects_lost_providers_without_using_positions(tmp_path):
    build_sample(tmp_path)
    original = invoke(tmp_path, "lint")
    assert original["exit_code"] == 0
    path = tmp_path / "lint.json"
    path.write_text(json.dumps(original))
    source = tmp_path / "native.c"
    text = source.read_text()
    source.write_text("\n\n" + text)
    assert invoke(tmp_path, "lint", "--baseline", path)["exit_code"] == 0
    source.write_text(text.replace('"print_int"', '"print_count"'))
    changed = invoke(tmp_path, "lint", "--baseline", path)
    assert changed["exit_code"] == 2
    assert changed["baseline"]["original_exit_code"] == 0
    assert changed["baseline"]["new"] == 1
    (issue,) = changed["findings"]
    assert (issue["code"], issue["module"], issue["field"]) == (
        "BASELINE_PROVIDER_LOST",
        "env",
        "print_int",
    )
