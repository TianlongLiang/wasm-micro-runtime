"""Replay overrides apply to every discovery and measurement in one invocation."""

import json

import pytest

from .cli_helpers import build_sample, invoke


def add_option(database, option):
    entries = json.loads(database.read_text())
    for entry in entries:
        entry["arguments"].insert(1, option)
    database.write_text(json.dumps(entries))


@pytest.mark.parametrize("mode", ["lint", "check", "layout"])
def test_drop_option_reaches_native_guest_and_portable_commands(tmp_path, mode):
    build_sample(tmp_path)
    for name in ("compile_commands.json", "guest_commands.json"):
        add_option(tmp_path / name, "-Wa,--demo-unknown")
    options = ["--native-source", "native.c"] if mode == "layout" else []
    assert invoke(tmp_path, mode, *options)["exit_code"] == 2
    before = {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    report = invoke(tmp_path, mode, *options, "--replay-drop=-Wa,--demo-unknown")
    assert report["exit_code"] == 0, report
    assert before == {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    # Each CLI run gets its own scope.
    assert invoke(tmp_path, mode, *options)["exit_code"] == 2


@pytest.mark.parametrize("mode", ["lint", "check", "layout"])
def test_keep_option_reaches_native_compiler_and_measurements(tmp_path, mode):
    build_sample(tmp_path)
    # The host build uses Clang, whose assembler accepts this diagnostic flag.
    add_option(tmp_path / "compile_commands.json", "-Wa,--no-warn")
    options = ["--native-source", "native.c"] if mode == "layout" else []
    # Force replay even for a switch normally omitted from measurements.
    add_option(tmp_path / "compile_commands.json", "-Wa,-I.")
    report = invoke(tmp_path, mode, *options, "--replay-keep=-Wa,-I.")
    assert report["exit_code"] == 0, report


def test_conflicting_replay_overrides_produce_input_diagnostic(tmp_path):
    build_sample(tmp_path)
    report = invoke(tmp_path, "check", "--replay-keep=-Wa,--demo", "--replay-drop=-Wa,--demo")
    assert report["exit_code"] == 2
    assert report["findings"][0]["code"] == "INPUT"
    assert "both --replay-keep and --replay-drop" in report["findings"][0]["message"]


@pytest.mark.parametrize(
    "options",
    [
        ["-MD", "-MF", "deps.d"],
        ["-MMD", "-MFdeps.d"],
        ["-Wp,-MD,deps.d"],
        ["-MJ", "deps.d"],
        ["-serialize-diagnostics", "deps.d"],
    ],
)
def test_keep_cannot_overwrite_recorded_side_outputs(tmp_path, options):
    build_sample(tmp_path)
    target = tmp_path / "deps.d"
    target.write_bytes(b"existing build output")
    path = tmp_path / "compile_commands.json"
    commands = json.loads(path.read_text())
    for command in commands:
        command["arguments"][1:1] = options
    path.write_text(json.dumps(commands))
    keep = ["--replay-keep=" + arg for arg in options if arg.startswith("-")]
    report = invoke(tmp_path, "lint", *keep)
    assert target.read_bytes() == b"existing build output"
    assert report["exit_code"] == 2
    assert not report["compilers"]["native"]
    assert report["findings"][0]["code"] == "INPUT"
