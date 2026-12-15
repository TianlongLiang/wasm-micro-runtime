"""Exercise both layout diagnostics using real native and wasm32 debug info."""
from pathlib import Path
import subprocess
import sys

import pytest

TOOL = Path(__file__).resolve().parents[1]
SAMPLE = TOOL.parents[1] / "samples/wasm-host-struct-consistent"
SDK = Path("/opt/wasi-sdk/bin")


def cli(*args, expected):
    result = subprocess.run([sys.executable, TOOL / "main.py", *args],
                            capture_output=True, text=True)
    assert result.returncode == expected, result.stdout + result.stderr
    return result.stdout


def test_empty_source_reports_no_coverage(tmp_path):
    source = tmp_path / "empty.c"
    source.write_text("int x;")
    result = cli("source", "--source", source, "--native-cc", "gcc",
                 "--wasi-sdk", SDK.parent, "--quiet", expected=2)
    assert "NO_COVERAGE" in result


def test_source_reports_unused_pointer_and_enum():
    args = ["source", "--source", SAMPLE / "src/native_impl.c",
            "--include-dir", SAMPLE / "shared", "--native-cc", "gcc",
            "--wasi-sdk", SDK.parent]
    assert "process_raw" in cli(*args, "--quiet", expected=0)
    broken = cli(*args, "--native-flags=-fshort-enums", "--verbose", expected=1)
    assert "device_report.status" in broken and "uint32_t" in broken
    assert "sensor_report" in broken


def compile_record(folder, name, fields, compiler):
    source = folder / (name + ".c")
    obj = source.with_suffix(".o")
    source.write_text("struct Good { int value; }; struct Good good;\n"
                      "struct Outer { struct Inner { " + fields +
                      " } inner; unsigned tail; }; struct Outer data;")
    subprocess.run([compiler, "-g", "-c", source, "-o", obj], check=True)
    return obj


@pytest.mark.parametrize("guest,host,code,status", [
    ("float v;", "unsigned v;", "LAYOUT_TYPE", 1),
    ("int v;", "unsigned v;", "LAYOUT_SIGNEDNESS", 1),
    ("unsigned char v[3];", "unsigned char v[4];", "LAYOUT_EXTENT", 1),
    ("int v[2][3];", "int v[3][2];", "LAYOUT_EXTENT", 1),
    ("unsigned v:3;", "unsigned v:5;", "LAYOUT_UNSUPPORTED", 2),
])
def test_binary_nested_types(tmp_path, guest, host, code, status):
    wasm = compile_record(tmp_path, "guest", guest, SDK / "clang")
    native = compile_record(tmp_path, "host", host, "gcc")
    result = cli("binary", "--native", native, "--wasm", wasm, "--structs", "Outer",
                 expected=status)
    assert code in result and "Outer.inner.v" in result


def test_binary_filter_and_missing_evidence(tmp_path):
    native = compile_record(tmp_path, "host", "int v;", "gcc")
    guest = compile_record(tmp_path, "guest", "float v;", SDK / "clang")
    args = ["binary", "--native", native, "--wasm", guest]
    assert "LAYOUT_TYPE" in cli(*args, expected=1)
    assert "Good" in cli(*args, "--structs", "Good", expected=0)
    assert "Missing" in cli(*args, "--structs", "Missing", expected=2)
    assert "INPUT" in cli(*args, "--llvm-dwarfdump", "/bin/false", expected=2)


def test_strict_cmake_propagates_a_failed_compiler(tmp_path):
    script = tmp_path / "probe.cmake"
    script.write_text(f'''include("{TOOL.parents[1]}/build-scripts/check_struct_layout.cmake")
check_wasm_struct_layout(SOURCE "{SAMPLE}/src/native_impl.c"
  INCLUDE_DIRS "{SAMPLE}/shared" NATIVE_CC "/bin/false" FATAL_ON_MISMATCH)
''')
    result = subprocess.run(["cmake", "-P", script], text=True, capture_output=True)
    assert result.returncode != 0
    assert "/bin/false exited" in result.stderr
