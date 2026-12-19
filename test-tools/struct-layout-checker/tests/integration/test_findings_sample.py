"""Run the dummy SDK scenarios through the checker CLI without target execution."""

import json
import shutil
import subprocess
import sys

from ..paths import ROOT


def test_findings_sample_reports_expected_outcomes_and_reuses_build(tmp_path):
    script = ROOT / "samples/wasm-api-check-findings/run.py"
    output = tmp_path / "existing"
    output.mkdir()
    sentinel = output / "keep.txt"
    sentinel.write_text("existing user file")
    for _ in range(2):
        result = subprocess.run(
            [
                sys.executable,
                str(script),
                "--native-cc",
                shutil.which("clang"),
                "--build",
                "existing",
                "--format",
                "json",
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        scenarios = {s["name"]: s for s in json.loads(result.stdout)}
        assert len(scenarios) >= 10
        assert all(s["ok"] for s in scenarios.values()), scenarios
        assert scenarios["main app"]["report"]["coverage"]["verified"] == 6
        assert scenarios["table registration"]["report"]["coverage"]["providers"] == 8
        assert scenarios["bitfield record"]["report"]["coverage"]["records_checked"] == 2
        assert sentinel.read_text() == "existing user file"


def test_review_sample_fixes_and_preserves_existing_probe_files(tmp_path):
    script = ROOT / "samples/wasm-api-check-review/run.py"
    directory = tmp_path / "native-save-temps"
    directory.mkdir()
    sentinel = directory / "wamr_probe_existing.i"
    sentinel.write_text("keep this build artifact")
    result = subprocess.run(
        [sys.executable, str(script), "--native-cc", shutil.which("clang"), "--build", str(tmp_path)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert sentinel.read_text() == "keep this build artifact"
    states = [line.split()[0] for line in result.stdout.splitlines()]
    assert states.count("FIXED") == 17
    assert states.count("OK") == 6
    assert len(states) == 23
