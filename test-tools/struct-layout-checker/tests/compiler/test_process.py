"""Check process timeout handling in the driver and discovery workers."""

import subprocess

import pytest

from utils.compiler import discovery
from utils.compiler.probe import measure
from utils.compiler.process import run, timeout, timeout_scope


def test_configured_timeout_covers_probes_and_tool_processes(tmp_path, monkeypatch):
    compiler = tmp_path / "slow"
    compiler.write_text("#!/bin/sh\nsleep 1\n")
    compiler.chmod(0o755)
    source = tmp_path / "api.c"
    source.write_text("int declaration;")
    monkeypatch.setenv("WAMR_API_TIMEOUT", "0.02")
    with pytest.raises(subprocess.TimeoutExpired):
        run([str(compiler)])
    with pytest.raises(ValueError, match="timed out"):
        measure(compiler, source, [], tmp_path, ["sizeof(int)"])


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "demo"])
def test_invalid_timeout_rejected_before_running_compiler(tmp_path, monkeypatch, value):
    monkeypatch.setenv("WAMR_API_TIMEOUT", value)
    with pytest.raises(ValueError, match="positive finite"):
        run([str(tmp_path / "missing")])


def test_timeout_override_applies_to_discovery_workers(monkeypatch):
    monkeypatch.setenv("WAMR_API_TIMEOUT", "42")
    monkeypatch.setattr(discovery, "commands", lambda *args, **kwargs: range(4))
    monkeypatch.setattr(discovery, "_read_unit", lambda *args: {"target": "x", "limit": timeout()})
    with timeout_scope(3):
        assert [u["limit"] for u in discovery.read_units("unused", "native")] == [3] * 4
