"""Measure compiler decisions without linking or executing target code."""
import json
import shutil
import subprocess

import pytest

from utils.compiler.probe import measure


@pytest.mark.parametrize("compiler,flags", [
    ("gcc", []), ("clang", []),
    ("/opt/wasi-sdk/bin/clang", ["--target=wasm32-wasi"]),
])
def test_actual_compiler_measures_layout_and_wide_comparisons(tmp_path, compiler, flags):
    if not shutil.which(compiler):
        pytest.skip(f"{compiler} is unavailable")
    source = tmp_path / "api.c"
    source.write_text("struct Data { unsigned value; unsigned char tag; };\n"
                      "enum Choice { ONE = 1, TWO = 2 };\n")
    expressions = ["sizeof(struct Data)", "_Alignof(struct Data)",
                   "offsetof(struct Data, tag)", "TWO == 2", "0",
                   "18446744073709551615ULL", "((unsigned __int128)1 << 100) == 0"]
    assert measure(compiler, source, flags, tmp_path, expressions)[1] == [
        8, 4, 4, 1, 0, 18446744073709551615, 0]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["api.c"]


def test_source_local_headers_and_preprocessor_flags_are_preserved(tmp_path):
    (tmp_path / "local.h").write_text("typedef struct Data { unsigned char tag;\n"
                                       "#ifdef WIDE\nunsigned value;\n#endif\n} Data;\n")
    source = tmp_path / "api.c"
    source.write_text('#include "local.h"\n')
    assert measure("gcc", source, ["-DWIDE=1", "-fpack-struct=1"], tmp_path,
                   ["sizeof(Data)", "offsetof(Data, value)"])[1] == [5, 1]


@pytest.mark.parametrize("expression", ["-1", "(unsigned __int128)1 << 100",
                                         "missing_identifier", "1 / 0", "3.5"])
def test_invalid_measurements_are_rejected(tmp_path, expression):
    source = tmp_path / "api.c"
    source.write_text("int declaration(void);\n")
    with pytest.raises(ValueError, match="probe"):
        measure("gcc", source, [], tmp_path, [expression])


def test_parse_errors_are_rejected(tmp_path):
    source = tmp_path / "api.c"
    source.write_text("syntax error!\n")
    with pytest.raises(ValueError, match="probe"):
        measure("gcc", source, [], tmp_path, ["sizeof(int)"])


def test_compiler_without_output_is_rejected(tmp_path):
    source = tmp_path / "api.c"
    source.write_text("int declaration(void);\n")
    with pytest.raises(ValueError, match="probe"):
        measure("gcc", source, ["-fsyntax-only"], tmp_path, ["sizeof(int)"])


def test_empty_request_does_not_launch_compiler(tmp_path):
    assert measure("missing-compiler", tmp_path / "missing.c", [], tmp_path, []) == (None, [])


def test_source_with_runtime_initialization_is_never_executed(tmp_path):
    source = tmp_path / "api.c"
    output = tmp_path / "executed"
    source.write_text('#include <stdio.h>\n'
                      'static void __attribute__((constructor)) init(void) {\n'
                      f'  FILE *f = fopen("{output}", "w"); fclose(f);\n'
                      '}\n')
    assert measure("gcc", source, ["-O3"], tmp_path, ["sizeof(unsigned)"])[1] == [4]
    assert not output.exists()


def test_byte_order_is_measured_without_predefined_macros(tmp_path):
    source = tmp_path / "api.c"
    source.write_text("int declaration(void);\n")
    assert measure("gcc", source, [], tmp_path, ["sizeof(int)"]) == ("little", [4])
    assert measure("gcc", source, ["-U__BYTE_ORDER__"], tmp_path,
                   ["sizeof(int)"]) == ("little", [4])


def test_compiler_errors_with_success_exit_are_rejected(tmp_path):
    # A real subprocess reproduces tools that report an error but return success.
    compiler = tmp_path / "compiler"
    compiler.write_text('#!/bin/sh\necho "error: unknown option" >&2\nexit 0\n')
    compiler.chmod(0o755)
    source = tmp_path / "api.c"
    source.write_text("int declaration(void);\n")
    with pytest.raises(ValueError, match="unknown option"):
        measure(compiler, source, [], tmp_path, ["sizeof(int)"])


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize("standard", ["c11", "gnu99"])
def test_strict_build_flags_are_preserved(tmp_path, compiler, standard):
    source = tmp_path / "api.c"
    source.write_text("struct Data { char a; int b; };\n")
    flags = ["-std=" + standard, "-Wall", "-Wextra", "-Werror"]
    assert measure(compiler, source, flags, tmp_path,
                   ["sizeof(struct Data)", "offsetof(struct Data, b)", "0", "1"])[1] == [8, 4, 0, 1]


def test_big_endian_cross_object_reports_target_order_and_values(tmp_path):
    source = tmp_path / "api.c"
    source.write_text("struct Data { char a; int b; };\n")
    assert measure("clang", source, ["--target=armeb-none-eabi", "-ffreestanding"], tmp_path,
                   ["sizeof(struct Data)", "0x0102030405060708ULL"]) == (
                       "big", [8, 0x0102030405060708])


def test_duplicate_object_payload_is_rejected(tmp_path):
    # Exercise the bytes reader using a real compiled object duplicated by a
    # wrapper, as may happen when an artifact contains multiple object images.
    compiler = tmp_path / "compiler"
    compiler.write_text('''#!/bin/sh
gcc "$@" || exit $?
while [ "$#" -gt 0 ]; do
    if [ "$1" = "-o" ]; then shift; object=$1; break; fi
    shift
done
cp "$object" "$object.copy"
cat "$object.copy" >> "$object"
''')
    compiler.chmod(0o755)
    source = tmp_path / "api.c"
    source.write_text("int declaration(void);\n")
    with pytest.raises(ValueError, match="missing or ambiguous"):
        measure(compiler, source, [], tmp_path, ["sizeof(int)"])


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_primary_source_include_level_is_preserved(tmp_path, compiler):
    source = tmp_path / "api.c"
    source.write_text("#if __INCLUDE_LEVEL__ == 0\n"
                      "struct Data { char values[8]; };\n"
                      "#else\nstruct Data { char values[4]; };\n#endif\n")
    assert measure(compiler, source, [], tmp_path, ["sizeof(struct Data)"])[1] == [8]


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_primary_source_filename_and_line_are_preserved(tmp_path, compiler):
    source = tmp_path / "api.c"
    source.write_text("_Static_assert(__INCLUDE_LEVEL__ == 0, \"primary source\");\n"
                      "_Static_assert(__LINE__ == 2, \"line number\");\n"
                      f"_Static_assert(sizeof(__FILE__) == sizeof({json.dumps(str(source))}), \"file name\");\n")
    assert measure(compiler, source, [], tmp_path, ["sizeof(unsigned)"])[1] == [4]


def test_local_headers_precede_user_quote_search_path(tmp_path):
    includes = tmp_path / "includes"
    includes.mkdir()
    (includes / "probe.c").write_text("#define FIELD_COUNT 2\n")
    (tmp_path / "probe.c").write_text("#define FIELD_COUNT 8\n")
    source = tmp_path / "api.c"
    source.write_text('#include "probe.c"\nstruct Data { char values[FIELD_COUNT]; };\n')
    assert measure("gcc", source, ["-iquote", str(includes)], tmp_path,
                   ["sizeof(struct Data)"])[1] == [8]


def test_configured_timeout_covers_probes_and_tool_processes(tmp_path, monkeypatch):
    import subprocess
    from utils.compiler.llvm import run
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
    from utils.compiler.llvm import run
    monkeypatch.setenv("WAMR_API_TIMEOUT", value)
    with pytest.raises(ValueError, match="positive finite"):
        run([str(tmp_path / "missing")])


def test_cli_timeout_override_is_scoped(monkeypatch):
    from argparse import Namespace
    from utils import audit
    from utils.compiler.llvm import timeout
    monkeypatch.setenv("WAMR_API_TIMEOUT", "42")
    seen = []
    def fake(args):
        seen.append(timeout())
        return {"findings": [], "exit_code": 0}
    monkeypatch.setattr(audit, "_audit", fake)
    audit.run(Namespace(command="lint", waivers=None, timeout=8.5))
    assert seen == [8.5]
    assert timeout() == 42


def test_timeout_override_applies_to_discovery_workers(monkeypatch):
    from utils.compiler import discovery
    from utils.compiler.llvm import timeout, timeout_scope
    monkeypatch.setenv("WAMR_API_TIMEOUT", "42")
    monkeypatch.setattr(discovery, "commands", lambda *args, **kwargs: range(4))
    monkeypatch.setattr(discovery, "_read_unit", lambda *args: {"target": "x", "limit": timeout()})
    with timeout_scope(3):
        assert [u["limit"] for u in discovery.read_units("unused", "native")] == [3] * 4


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize("token", ["api.c", "./api.c", "subdir/api.c"])
def test_quoted_header_builtin_file_name_matches_the_original_build(tmp_path, compiler, token):
    source = tmp_path / token
    source.parent.mkdir(exist_ok=True)
    (source.parent / "payload.h").write_text("struct Packet { char name[sizeof(__FILE__)]; };")
    source.write_text('#include "payload.h"\n')
    # The original command is the reference for compiler-specific header spelling.
    expanded = subprocess.check_output([compiler, "-E", "-P", token], cwd=tmp_path, text=True)
    name = expanded.split('sizeof("')[1].split('"')[0]
    assert measure(compiler, token, [], tmp_path, ["sizeof(struct Packet)"])[1] == [len(name) + 1]
