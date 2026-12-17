"""Check available C sources against actual linked Wasm import types."""
import json
import shutil
import subprocess
import sys

import pytest

from utils.paths import ROOT, TOOL_DIR
from utils.report import finding, summarize

from .cli_helpers import build_guest, invoke


SAMPLE = ROOT / "samples/wasm-host-struct-consistent"


@pytest.mark.parametrize("script,option", [
    (TOOL_DIR / "main.py", "check"),
    (SAMPLE / "prepare_sample.py", "--short-enums"),
])
def test_cli_help_from_outside_tool_directory(tmp_path, script, option):
    proc = subprocess.run([sys.executable, "-E", "-S", script, "--help"],
                          cwd=tmp_path, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert option in proc.stdout


def build_fixture(tmp, change=None):
    for header in (SAMPLE / "shared").glob("*.h"):
        shutil.copy(header, tmp)
    host = (SAMPLE / "src/native_impl.c").read_text() + '''
void register_app(void) {
    wasm_runtime_register_natives("env", native_symbols, 4);
}
'''
    guest = (SAMPLE / "wasm-app/main.c").read_text()
    if change == "wrapper":
        host = host.replace("env, int value)", "env, long long value)")
    if change == "signature":
        host = host.replace('"(i)", NULL', '"(I)", NULL')
    if change == "guest":
        guest = guest.replace("print_int(int value)", "print_int(long long value)")
    if change == "missing":
        host = host.replace('"print_int"', '"renamed"')
    if change == "opaque":
        host = host.replace("struct sensor_report *rpt", "void *rpt").replace(
            '"process_report", process_report_native, "(*~)i"',
            '"process_report", process_report_native, "(*i)i"')
    (tmp / "native.c").write_text(host)
    (tmp / "guest.c").write_text(guest)
    flags = ["-I" + str(ROOT / "core/iwasm/include")]
    if change in ("short", "32bit"):
        flags += ["-fshort-enums" if change == "short" else "-m32"]
    args = [shutil.which("clang"), "--target=x86_64-linux-gnu", *flags,
            "-c", "native.c", "-o", "native.o"]
    subprocess.run(args, cwd=tmp, check=True)
    (tmp / "compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp), "file": "native.c", "arguments": args}]))
    build_guest(tmp / "guest.c", tmp, "wasm32", "-g")


def test_matching_c_build_and_database_paths(tmp_path):
    build_fixture(tmp_path)
    assert invoke(tmp_path, "lint")["exit_code"] == 0
    result = invoke(tmp_path)
    assert result["exit_code"] == 0, result["findings"]
    assert result["coverage"]["providers"] == 4
    assert result["coverage"]["imports"] == result["coverage"]["verified"] == 3
    assert result["coverage"]["records_checked"] == 2
    assert invoke(tmp_path, native_db=tmp_path,
                  guest_db=tmp_path / "guest_commands.json")["exit_code"] == 0
    database = tmp_path / "compile_commands.json"
    commands = json.loads(database.read_text())
    commands[0]["arguments"].remove("--target=x86_64-linux-gnu")
    database.write_text(json.dumps(commands))
    assert invoke(tmp_path)["exit_code"] == 0


@pytest.mark.parametrize("mutation,code,path", [
    ("guest", "IMPORT_TYPE", "param[0]"),
    ("signature", "IMPORT_TYPE", "param[0]"),
    ("wrapper", "WRAPPER_TYPE", "param[0]"),
    ("short", "LAYOUT", "param[0].status"),
    ("32bit", "LAYOUT", "param[0].info.serial"),
    ("missing", "MISSING_PROVIDER", ""),
])
def test_independent_drift(tmp_path, mutation, code, path):
    build_fixture(tmp_path, mutation)
    result = invoke(tmp_path)
    assert result["exit_code"] == 1, result["findings"]
    assert any(item["code"].startswith(code) and item["path"] == path
               for item in result["findings"]), result["findings"]


def test_erased_pointee_remains_unverified(tmp_path):
    build_fixture(tmp_path, "opaque")
    result = invoke(tmp_path)
    assert result["exit_code"] == 2, result["findings"]
    assert any(f["code"] == "MEMORY_ROLE" for f in result["findings"])


@pytest.mark.parametrize("problem", ["missing_database", "missing_source", "no_declarations",
                                      "cpp", "duplicate", "wrong_target"])
def test_unusable_guest_c_cannot_fall_back_to_debug_info(tmp_path, problem):
    build_fixture(tmp_path)
    database = tmp_path / "guest_commands.json"
    commands = json.loads(database.read_text())
    if problem == "missing_database":
        database.unlink()
    elif problem == "missing_source":
        (tmp_path / "guest.c").unlink()
    elif problem == "no_declarations":
        (tmp_path / "guest.c").write_text("int unrelated(void) { return 0; }")
    elif problem == "cpp":
        (tmp_path / "guest.c").rename(tmp_path / "guest.cpp")
        commands[0]["file"] = "guest.cpp"
        commands[0]["arguments"][-3] = "guest.cpp"
    elif problem == "duplicate":
        commands *= 2
    else:
        commands[0]["arguments"][1] = "--target=x86_64-linux-gnu"
    if database.exists():
        database.write_text(json.dumps(commands))
    result = invoke(tmp_path)
    assert result["exit_code"] == 2, result


def test_no_function_imports_is_incomplete(tmp_path):
    build_fixture(tmp_path)
    (tmp_path / "empty.wat").write_text("(module)")
    subprocess.run(["wat2wasm", tmp_path / "empty.wat", "-o", tmp_path / "main.wasm"], check=True)
    assert invoke(tmp_path)["exit_code"] == 2


def test_incomplete_beats_mismatch():
    findings = [finding("mismatch", "WRAPPER_TYPE", "wrong width")]
    assert summarize(findings, {})["exit_code"] == 1
    findings.append(finding("unverified", "MISSING", "unknown role"))
    assert summarize(findings, {})["exit_code"] == 2
