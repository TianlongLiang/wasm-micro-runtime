"""Exercise the complete review sample and combine the critical registration cases."""

import importlib.util
import shutil
import subprocess
import sys

import pytest

from ..paths import ROOT
from .cli_helpers import SDK, run_cli

REVIEW = ROOT / "samples/wasm-api-check-review"


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
def test_every_review_scenario_is_fixed(tmp_path, monkeypatch, compiler):
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    result = subprocess.run(
        [
            sys.executable,
            REVIEW / "run.py",
            "--native-cc",
            shutil.which(compiler),
            "--wasi-cc",
            SDK / "bin/clang",
            "--build",
            tmp_path / "build",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == 42, result.stdout
    unexpected = [line for line in lines if line.split()[0] not in {"FIXED", "OK", "SKIPPED"}]
    assert not unexpected, "\n".join(unexpected)
    for line in lines:
        if line.split()[0] == "SKIPPED":
            assert "(-m32)" in line, line


@pytest.mark.parametrize("compiler", ["clang", "gcc", "ccac"])
def test_lookup_and_long_registration_loop_keep_alignment_evidence(tmp_path, monkeypatch, compiler):
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    # Keep the sample headers intact and compile every unit independently.
    sources = tmp_path / "sdk"
    for directory in ("guest", "native", "shared"):
        shutil.copytree(REVIEW / directory, sources / directory)
    loop = (sources / "native/register_loop.c").read_text()
    start = loop.index("#define DEMO_P_COUNT(fmt)")
    end = loop.index("\n\n#ifdef DEMO_LOG_SHORT", start)
    terms = " + ".join(f"DEMO_P_32(fmt, {i})" for i in range(0, 256, 32))
    loop = loop[:start] + "#define DEMO_P_COUNT(fmt) (" + terms + ")" + loop[end:]
    (sources / "native/register_combined.c").write_text(loop)
    reader = (sources / "native/register_lookup.c").read_text()
    reader = reader[: reader.index("bool demo_register_natives(void)")]
    (sources / "native/lookup_reader.c").write_text(reader)

    spec = importlib.util.spec_from_file_location("review_build", REVIEW / "utils/build.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    build.HERE, build.ROOT = sources, ROOT
    flags = ["-std=c17", "-Werror"]
    driver = shutil.which(compiler)
    if compiler == "ccac":
        # Exercise the vendor replay path with actual ILP32 objects. The
        # licensed driver is only used by the standalone sample on request.
        tool = tmp_path / "ccac"
        tool.write_text("""#!/bin/sh
[ "$1" = "-Hnocopyr" ] || exit 7
shift
if [ "$1" = "-Humake" ]; then
    case " $* " in *" -E "*) exit 8 ;; esac
    shift
fi
exec clang -m32 -fshort-enums -D__CCAC__=1 -D__LITTLE_ENDIAN__=1 "$@"
""")
        tool.chmod(0o755)
        driver = str(tool)
        flags[:0] = ["-Hnocopyr", "-Humake"]
    native = build.native_db(
        tmp_path / "native",
        driver,
        "register_combined.c",
        extra=flags,
        files=[*build.NATIVE_FILES, "lookup_reader.c"],
    )
    guest, wasm = build.guest_db(tmp_path / "guest", str(SDK / "bin/clang"), "app_port.c")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    lint = run_cli(tmp_path, "lint", "--native-db", native)
    assert lint["exit_code"] == 0, lint
    assert lint["coverage"]["providers"] == 17, lint
    report = run_cli(tmp_path, "check", "--native-db", native, "--guest-db", guest, "--wasm", wasm)
    assert report["exit_code"] == 1, report
    assert report["coverage"]["providers"] == 17, report
    imports = {item["field"]: item for item in report["imports"]}
    assert imports["demo_app_port_enqueue"]["status"] == "mismatch", report
    assert imports["demo_app_port_apply_ops"]["status"] == "verified", report
    assert all(item["provider_complete"] for item in imports.values())
    if compiler == "ccac":
        assert imports["demo_app_port_get_time"]["status"] == "verified", report
    assert any(
        f["code"] == "LAYOUT_ALIGNMENT"
        and f["status"] == "mismatch"
        and f.get("field") == "demo_app_port_enqueue"
        for f in report["findings"]
    )
    assert not any(
        f["code"] in {"TABLE_DYNAMIC", "PROVIDER_DYNAMIC", "PROVIDER_UNRESOLVED"}
        for f in report["findings"]
    ), report
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
