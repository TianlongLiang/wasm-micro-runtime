"""Compiler identity belongs to the compiler used after command mapping."""

import json
from pathlib import Path
import shutil

import pytest

from .cli_helpers import SDK, build_sample, invoke


@pytest.mark.parametrize("mode", ["check", "lint", "layout"])
@pytest.mark.parametrize("mapped", [True, False])
def test_cli_identifies_compilers_on_both_sides(tmp_path, mode, mapped):
    build_sample(tmp_path)
    command_file = tmp_path / "compile_commands.json"
    (entry,) = json.loads(command_file.read_text())
    options = ["--native-source", "native.c"] if mode == "layout" else []
    if mapped:
        entry["arguments"][0] = "C:/sdk/host.exe"
        command_file.write_text(json.dumps([entry]))
        options.extend(["--native-path-map", "C:/sdk/host.exe=" + shutil.which("clang")])
    report = invoke(tmp_path, mode, *options)
    assert report["exit_code"] == 0, report
    (native,) = report["compilers"]["native"]
    assert native["recorded_executable"] == entry["arguments"][0]
    assert Path(native["executable"]).samefile(shutil.which("clang"))
    assert "clang version" in native["version"]
    assert native["mapped"] == mapped
    if mode == "lint":
        assert not report["compilers"]["guest"]
    else:
        (guest,) = report["compilers"]["guest"]
        assert Path(guest["executable"]).samefile(SDK / "bin/clang")
        assert not guest["mapped"] and "clang version" in guest["version"]
        assert guest["targets"][0].startswith("wasm32")


def test_invalid_replay_never_probes_a_compiler_version(tmp_path):
    tool = tmp_path / "driver"
    tool.write_text("#!/bin/sh\necho invoked > invocation\n")
    tool.chmod(0o755)
    entry = dict(
        directory=str(tmp_path),
        file="native.c",
        arguments=[str(tool), "-c", "native.c", "-o", "native.o"],
    )
    (tmp_path / "compile_commands.json").write_text(json.dumps([entry]))
    (tmp_path / "native.o").write_bytes(b"unchanged")
    result = invoke(tmp_path, "lint", "--replay-keep=-o")
    assert result["exit_code"] == 2
    assert result["compilers"] == {"native": [], "guest": []}
    assert not (tmp_path / "invocation").exists()
    assert (tmp_path / "native.o").read_bytes() == b"unchanged"
