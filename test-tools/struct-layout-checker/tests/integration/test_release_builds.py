"""Replay the application's release flags and choose a CMake target."""

import json
import shutil
import subprocess
import sys

import pytest

from ..paths import ROOT, TOOL_DIR
from .cli_helpers import build_sample, build_guest, build_native, invoke, link_guest


def rebuild_guest(build, flags):
    db = build / "guest_commands.json"
    (entry,) = json.loads(db.read_text())
    args = entry["arguments"]
    args[1:1] = flags
    subprocess.run(args, cwd=build, check=True)
    db.write_text(json.dumps([entry]))


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_lto_and_stack_usage_on_both_sides(tmp_path, compiler):
    build_sample(tmp_path)
    flags = ["-flto", "-fstack-usage", "-Os"]
    build_native(
        tmp_path,
        *flags,
        "-fshort-enums",
        "-I" + str(ROOT / "core/iwasm/include"),
        compiler=compiler,
    )
    rebuild_guest(tmp_path, flags)
    link_guest(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    result = invoke(tmp_path)
    assert result["exit_code"] == 1, result
    assert any(f["path"] == "param[0].status" for f in result["findings"])
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_probe_does_not_touch_gcc_side_outputs(tmp_path):
    build_sample(tmp_path)
    build_native(
        tmp_path,
        "-fcallgraph-info=su",
        "-fstack-usage",
        "-gsplit-dwarf",
        "-g",
        "--coverage",
        "-fprofile-arcs",
        "-ftest-coverage",
        "-I" + str(ROOT / "core/iwasm/include"),
    )
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    result = invoke(tmp_path)
    assert result["exit_code"] == 0, result
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_target_filter_selects_exact_output_directory(tmp_path):
    build_sample(tmp_path)
    for db in ["guest_commands.json", "compile_commands.json"]:
        path = tmp_path / db
        (entry,) = json.loads(path.read_text())
        alt = dict(
            entry,
            arguments=entry["arguments"] + ["-fno-such-flag"],
            output="CMakeFiles/my_app.dir/x.o",
        )
        entry["arguments"][-1] = "nested/CMakeFiles/app.dir/source.o"
        path.write_text(json.dumps([entry, alt]))
    assert invoke(tmp_path)["exit_code"] == 2
    args = [
        sys.executable,
        TOOL_DIR / "main.py",
        "check",
        "--wasm",
        "main.wasm",
        "--guest-target",
        "app",
        "--native-target",
        "app",
    ]
    proc = subprocess.run(args, cwd=tmp_path, capture_output=True, text=True)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "verified=3" in proc.stdout
    assert subprocess.run([*args[:-1], "unknown"], cwd=tmp_path).returncode == 2


@pytest.mark.parametrize("suffix,flags", [(".i", []), (".generated", ["-x", "c"])])
def test_generated_guest_sources(tmp_path, suffix, flags):
    build_sample(tmp_path)
    source = tmp_path / ("guest" + suffix)
    if suffix == ".i":
        subprocess.run(
            ["/opt/wasi-sdk/bin/clang", "--target=wasm32", "-E", "guest.c", "-o", source],
            cwd=tmp_path,
            check=True,
        )
    else:
        source.write_text((tmp_path / "guest.c").read_text())
    build_guest(source, tmp_path, "wasm32", *flags)
    result = invoke(tmp_path)
    assert result["exit_code"] == 0, result
    assert result["coverage"]["records_checked"] == 2


def test_mixed_cpp_database_must_not_pass_as_c(tmp_path):
    build_sample(tmp_path)
    path = tmp_path / "compile_commands.json"
    (entry,) = json.loads(path.read_text())
    path.write_text(
        json.dumps([entry, dict(entry, file="other.cpp", arguments=["clang++", "-c", "other.cpp"])])
    )
    result = invoke(tmp_path)
    assert result["exit_code"] == 2
    assert "other.cpp" in result["findings"][0]["message"]


@pytest.mark.skipif(not shutil.which("arm-none-eabi-gcc"), reason="Arm cross GCC unavailable")
def test_arm_gcc_layout_with_ilp32(tmp_path):
    source = tmp_path / "guest.c"
    header = "typedef struct { unsigned tag; long value; } Event;\n"
    source.write_text(
        header + "extern int send(Event *); int run(void) {Event e = {0}; return send(&e);}"
    )
    (tmp_path / "native.c").write_text(header)
    build_guest(source, tmp_path, "wasm32")
    build_native(
        tmp_path, "-ffreestanding", "-mcpu=cortex-m4", "-mthumb", compiler="arm-none-eabi-gcc"
    )
    result = invoke(tmp_path, "layout")
    assert result["exit_code"] == 0, result
    assert result["imports"][0]["records"][0]["native_size"] == 8


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_preprocessed_native_preserves_layout_and_registration(tmp_path, compiler):
    build_sample(tmp_path)
    subprocess.run(
        [compiler, "-I" + str(ROOT / "core/iwasm/include"), "-E", "native.c", "-o", "native.i"],
        cwd=tmp_path,
        check=True,
    )
    args = [compiler, "-fshort-enums", "-c", "native.i", "-o", "native.o"]
    subprocess.run(args, cwd=tmp_path, check=True)
    (tmp_path / "compile_commands.json").write_text(
        json.dumps([{"directory": str(tmp_path), "file": "native.i", "arguments": args}])
    )
    result = invoke(tmp_path)
    assert result["exit_code"] == 1, result
    assert result["coverage"]["providers"] == 3
    assert any(f["path"] == "param[0].status" for f in result["findings"])
    assert not any(f["code"] == "FEATURE_CONFIG" for f in result["findings"])


@pytest.mark.parametrize("mutation", [None, "short"])
@pytest.mark.parametrize("markers", ["normal", "none", "line"])
def test_preprocessed_text_compiled_as_c_matches_plain_records(tmp_path, mutation, markers):
    build_sample(tmp_path, mutation)
    guest = tmp_path / "guest.c"
    guest.write_text("#include <stddef.h>\n" + guest.read_text())
    build_guest(guest, tmp_path, "wasm32")
    plain = invoke(tmp_path)
    db = tmp_path / "guest_commands.json"
    original = json.loads(db.read_text())
    generated = tmp_path / "app_gen.i"
    subprocess.run(
        ["/opt/wasi-sdk/bin/clang", "--target=wasm32", "-E",
         *([] if markers == "normal" else ["-P"]), guest, "-o", generated],
        check=True,
    )
    if markers == "line":
        generated.write_text('#line 1 "app.c"\n' + generated.read_text())
    build_guest(generated, tmp_path, "wasm32", "-Oz", "-flto", "-x", "c")
    if markers == "none":
        db.write_text(json.dumps(original + json.loads(db.read_text())))
    result = invoke(tmp_path)
    assert result["exit_code"] == plain["exit_code"] == int(mutation == "short"), result
    assert result["coverage"]["records_checked"] == 2
    assert {i["field"]: i["records"] for i in result["imports"]} == {
        i["field"]: i["records"] for i in plain["imports"]
    }
    if mutation:
        assert any(f["path"] == "param[0].status" for f in result["findings"])


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize("explicit_c", [False, True])
def test_preprocessed_native_cannot_silently_lose_feature_configuration(
    tmp_path, compiler, explicit_c
):
    from utils.compiler.discovery import read_units
    from utils.checks.bindings import providers

    build_sample(tmp_path)
    source = tmp_path / "native.c"
    source.write_text("#define WASM_ENABLE_REF_TYPES 1\n" + source.read_text())
    generated = tmp_path / "native.i"
    subprocess.run(
        [
            compiler,
            "-I" + str(ROOT / "core/iwasm/include"),
            "-E",
            *(["-P"] if explicit_c else []),
            str(source),
            "-o",
            str(generated),
        ],
        check=True,
    )
    arguments = [
        compiler,
        *(["-x", "c"] if explicit_c else []),
        "-c",
        str(generated),
        "-o",
        "native.o",
    ]
    (tmp_path / "compile_commands.json").write_text(
        json.dumps([{"directory": str(tmp_path), "file": str(generated), "arguments": arguments}])
    )
    rows, errors = providers(read_units(tmp_path, "native"))
    assert len(rows) == 3
    assert not errors
    assert all(row["features"]["unknown"] for row in rows)
    assert invoke(tmp_path, "lint")["exit_code"] == 0
    text = generated.read_text()
    assert '"(i)"' in text
    generated.write_text(text.replace('"(i)"', '"(r)"'))
    report = invoke(tmp_path, "lint")
    assert report["exit_code"] == 2
    assert [(f["field"], f["code"]) for f in report["findings"]] == [
        ("print_int", "FEATURE_CONFIG")
    ]
    assert "native.i" in report["findings"][0]["message"]
    waiver = tmp_path / "waiver.json"
    waiver.write_text(json.dumps([{"import": "env.print_int", "code": "FEATURE_CONFIG",
                                   "path": "", "reason": "Reviewed generated configuration"}]))
    waived = invoke(tmp_path, "lint", "--waivers", waiver)
    assert waived["exit_code"] == 0 and len(waived["waived"]) == 1
    assert waived["coverage"]["waived"] == 1
    assert waived["coverage"]["unverified"] == 0
    assert [r["field"] for r in waived["providers"] if r["status"] == "waived"] == ["print_int"]
    # The linked import takes i32. No supported feature setting turns it
    # into a reference, even if the reviewer accepts the lost macros.
    linked = invoke(tmp_path, "check", "--waivers", waiver)
    assert linked["exit_code"] == 1
    assert any(f["code"] == "IMPORT_TYPE" and f["field"] == "print_int"
               for f in linked["findings"])


def test_lost_reference_configuration_cannot_become_a_signature_mismatch():
    from utils.checks.bindings import _features
    from utils.checks.signatures import check_wrapper

    diagnostics = []
    features = _features(
        [{"source": "native.i", "feature_macros": {}, "feature_macros_lost": True}], diagnostics
    )
    registration = {"signature": "(r)i", "features": features, "function": None}
    errors = check_wrapper(registration)
    assert any(f["code"] == "FEATURE_CONFIG" for f in errors)
    assert not any(f["status"] == "mismatch" for f in errors)
    registration["features"] = {"reference_types": False}
    assert any(f["status"] == "mismatch" for f in check_wrapper(registration))


def test_unresolved_feature_macro_cannot_become_a_signature_mismatch():
    from utils.checks.bindings import _features
    from utils.checks.signatures import check_wrapper

    diagnostics = []
    features = _features(
        [{"source": "native.c", "feature_macros": {"WASM_ENABLE_REF_TYPES": None}}], diagnostics
    )
    errors = check_wrapper({"signature": "(r)i", "features": features, "function": None})
    assert any(f["code"] == "FEATURE_CONFIG" for f in errors)
    assert not any(f["status"] == "mismatch" for f in errors)


def test_cmake_forwards_additional_checker_arguments(tmp_path):
    # Inspect generated commands so this checks argument boundaries without
    # requiring compiler databases or Wasm artifacts for a native build.
    source = ROOT / "product-mini/platforms/linux"
    build = tmp_path / "cmake"
    module = tmp_path / "app.wasm"
    module.write_bytes(b"")
    flags = ["-DWAMR_BUILD_SIMD=0", "-DWAMR_CHECK_STRUCT_LAYOUT=ON",
             "-DWAMR_API_WASM=" + str(module),
             "-DWAMR_API_LAYOUT_SOURCE=" + str(tmp_path / "shared.c"),
             "-DWAMR_API_ARGS=--native-target;runtime_lib;--waivers;" +
             str(tmp_path / "reviewed exceptions.json") + ";--format;json",
             "-DWAMR_API_CHECK_ARGS=--guest-target;one;--guest-target;two;--wasm;" +
             str(tmp_path / "second app.wasm"),
             "-DWAMR_API_LAYOUT_ARGS=--guest-target;one;--shared-header;" +
             str(tmp_path / "shared types.h")]
    subprocess.run(["cmake", "-G", "Unix Makefiles", "-S", str(source),
                    "-B", str(build), *flags], check=True, capture_output=True)
    for target in ("check_wamr_api", "check_wamr_layout"):
        text = (build / "CMakeFiles" / (target + ".dir") / "build.make").read_text()
        assert "--native-target runtime_lib" in text
        assert "--format json" in text
        assert '"' + str(tmp_path / "reviewed exceptions.json") + '"' in text
        assert "--guest-target one" in text
        if target == "check_wamr_api":
            assert "--guest-target two" in text and "second app.wasm" in text
            assert "--shared-header" not in text
        else:
            assert "--shared-header" in text and "shared types.h" in text
            assert "--guest-target two" not in text and "second app.wasm" not in text


@pytest.mark.parametrize("flags, unsigned", [
    (["-fno-signed-char"], True),
    (["-funsigned-char"], True),
    (["-funsigned-char", "-fno-unsigned-char"], False),
    (["-fno-signed-char", "-fsigned-char"], False),
])
def test_gcc_char_options_apply_in_order_to_wrapper_arguments(tmp_path, flags, unsigned):
    guest = tmp_path / "guest.c"
    guest.write_text("extern int demo(char); int run(void) { return demo(-1); }")
    (tmp_path / "native.c").write_text("""
typedef struct WASMExecEnv *wasm_exec_env_t;
typedef struct NativeSymbol { const char *symbol; void *func_ptr;
    const char *signature; void *attachment; } NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static int wrap(wasm_exec_env_t env, char value) { return value; }
static NativeSymbol table[] = {{"demo", wrap, "(i)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""")
    build_guest(guest, tmp_path, "wasm32", "-fsigned-char")
    build_native(tmp_path, *flags)
    result = invoke(tmp_path)
    assert result["exit_code"] == (2 if unsigned else 0), result
    assert [f["code"] for f in result["findings"]] == (["WRAPPER_NARROW"] if unsigned else [])


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
@pytest.mark.parametrize("macro", ["__FILE__", "__BASE_FILE__"])
@pytest.mark.parametrize("relative", [True, False])
def test_source_name_dependent_layout_uses_recorded_input(tmp_path, compiler, macro, relative):
    shared = "struct Packet { char path[sizeof(" + macro + ")]; unsigned value; };\n"
    guest = tmp_path / "guests.c"
    guest.write_text(shared + """
extern int api(struct Packet *);
int run(void) { struct Packet p = {0}; return api(&p); }
""")
    (tmp_path / "native.c").write_text(shared + """
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {const char *symbol; void *func_ptr;
    const char *signature; void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static int wrap(wasm_exec_env_t env, struct Packet *p) { return p->value; }
static NativeSymbol table[] = {{"api", wrap, "(*)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""")
    build_guest(guest, tmp_path, "wasm32")
    build_native(tmp_path, compiler=compiler)
    path = tmp_path / "compile_commands.json"
    entry, = json.loads(path.read_text())
    # The database file property and the actual input token can differ.
    if relative:
        entry["file"] = str(tmp_path / "native.c")
    else:
        entry["arguments"][2] = str(tmp_path / "native.c")
        subprocess.run(entry["arguments"], cwd=tmp_path, check=True)
    path.write_text(json.dumps([entry]))
    for command in ("check", "layout"):
        result = invoke(tmp_path, command)
        assert result["exit_code"] == (1 if relative else 0), result
        record, = result["imports"][0]["records"]
        if relative:
            assert record["native_size"] == 16 < record["guest_size"]
            assert any(f["code"] == "LAYOUT_EXTENT" for f in result["findings"])


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
@pytest.mark.parametrize("token", ["./alias.c", "src/../alias.c", "src/linked.c"])
def test_source_spelling_survives_discovery_and_measurement(tmp_path, compiler, token):
    from utils.compiler.discovery import read_units
    from utils.compiler.layouts import measure_records

    directory = tmp_path / "src"
    directory.mkdir()
    (tmp_path / "api.h").write_text("#define VALUE 1\n")
    (directory / "api.h").write_text("#define VALUE 2\n")
    source = tmp_path / "alias.c"
    source.write_text("""
#include "api.h"
struct Data { char path[sizeof(__FILE__)]; char tag[VALUE]; };
""")
    (directory / "linked.c").symlink_to(source)
    args = [compiler, "-c", token, "-o", "demo.o"]
    subprocess.run(args, cwd=tmp_path, check=True)
    db = tmp_path / "compile_commands.json"
    db.write_text(json.dumps([{"directory": str(tmp_path), "file": str(source), "arguments": args}]))
    unit, = read_units(db, "native")
    assert unit["source"] == str(source)
    record = next(r for r in unit["records"] if r["name"] == "Data")
    key = record["id"]
    expected = len(token) + 1 + (2 if token == "src/linked.c" else 1)
    assert record["size"] == expected
    assert measure_records(unit, {key}, unit["_command"])[key]["size"] == expected
