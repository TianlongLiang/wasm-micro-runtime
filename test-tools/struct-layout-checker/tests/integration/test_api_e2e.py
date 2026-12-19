"""Check available C sources against actual linked Wasm import types."""
import json
import shutil
import subprocess
import sys

import pytest

from ..paths import TOOL_DIR
from utils.report import finding, summarize

from .cli_helpers import SAMPLE, build_sample, invoke


@pytest.mark.parametrize("script,option", [
    (TOOL_DIR / "main.py", "check"),
    (SAMPLE / "prepare_sample.py", "--short-enums"),
])
def test_cli_help_from_outside_tool_directory(tmp_path, script, option):
    proc = subprocess.run([sys.executable, "-E", "-S", script, "--help"],
                          cwd=tmp_path, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert option in proc.stdout


def test_matching_c_build_and_database_paths(tmp_path):
    build_sample(tmp_path)
    assert invoke(tmp_path, "lint")["exit_code"] == 0
    result = invoke(tmp_path)
    assert result["exit_code"] == 0, result["findings"]
    assert result["coverage"]["providers"] == 3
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
    ("wide_enum", "LAYOUT_ENUM", "param[0].status"),
    ("32bit", "LAYOUT", "param[0].info.serial"),
    ("missing", "MISSING_PROVIDER", ""),
])
def test_independent_drift(tmp_path, mutation, code, path):
    build_sample(tmp_path, mutation)
    result = invoke(tmp_path)
    assert result["exit_code"] == 1, result["findings"]
    assert any(item["code"].startswith(code) and item["path"] == path
               for item in result["findings"]), result["findings"]


def test_erased_pointee_remains_unverified(tmp_path):
    build_sample(tmp_path, "opaque")
    result = invoke(tmp_path)
    assert result["exit_code"] == 2, result["findings"]
    assert any(f["code"] == "MEMORY_ROLE" for f in result["findings"])


@pytest.mark.parametrize("problem", ["missing_database", "missing_source", "no_declarations",
                                      "cpp", "duplicate", "wrong_target"])
def test_unusable_guest_c_cannot_fall_back_to_debug_info(tmp_path, problem):
    build_sample(tmp_path)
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


@pytest.mark.skipif(not shutil.which("wat2wasm"), reason="wat2wasm is unavailable")
def test_no_function_imports_is_incomplete(tmp_path):
    build_sample(tmp_path)
    (tmp_path / "empty.wat").write_text("(module)")
    subprocess.run(["wat2wasm", tmp_path / "empty.wat", "-o", tmp_path / "main.wasm"], check=True)
    assert invoke(tmp_path)["exit_code"] == 2


def test_mismatch_beats_incomplete_in_either_order():
    findings = [finding("mismatch", "WRAPPER_TYPE", "wrong width")]
    assert summarize(findings, {})["exit_code"] == 1
    findings.append(finding("unverified", "MISSING", "unknown role"))
    assert summarize(findings, {})["exit_code"] == 1
    assert summarize(findings[::-1], {})["exit_code"] == 1
    assert summarize(findings[1:], {})["exit_code"] == 2
    assert summarize([], {})["exit_code"] == 0


def test_empty_native_selection_cannot_establish_missing_providers(tmp_path):
    build_sample(tmp_path)
    source = tmp_path / "native.c"
    source.write_text(source.read_text().split("void register_app")[0])
    report = invoke(tmp_path)
    assert report["exit_code"] == 2
    assert report["coverage"]["providers"] == 0
    assert {f["code"] for f in report["findings"]} == {"NO_COVERAGE", "PROVIDER_UNRESOLVED"}
    assert all(imp["status"] == "unverified" for imp in report["imports"])


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "demo"])
def test_cli_rejects_invalid_process_timeout(tmp_path, value):
    proc = subprocess.run([sys.executable, TOOL_DIR / "main.py", "lint",
                           "--timeout", value], cwd=tmp_path, capture_output=True, text=True)
    assert proc.returncode == 2
    assert "--timeout" in proc.stderr
    assert "Traceback" not in proc.stderr


def test_invalid_timeout_environment_is_reported_as_input(tmp_path, monkeypatch):
    monkeypatch.setenv("WAMR_API_TIMEOUT", "nan")
    result = invoke(tmp_path, "lint")
    assert result["exit_code"] == 2
    assert "positive finite" in result["findings"][0]["message"]


@pytest.mark.parametrize("mutation,status,exit_code", [(None, "verified", 0), ("wrapper", "mismatch", 1)])
def test_lint_lists_provider_verdicts_without_claiming_guest_imports(
    tmp_path, mutation, status, exit_code
):
    build_sample(tmp_path, mutation)
    report = invoke(tmp_path, "lint")
    assert report["scope"] == "lint"
    assert report["exit_code"] == exit_code
    assert report["imports"] == []
    assert len(report["providers"]) == report["coverage"]["providers"] == 3
    assert report["coverage"]["verified"] == (3 if exit_code == 0 else 2)
    row = next(r for r in report["providers"] if r["field"] == "print_int")
    assert row["module"] == "env" and row["status"] == status
    assert row["table"] == "native_symbols" and row["mode"] == "normal"
    assert row["signature"] == "(i)" and row["wrapper"] and row["location"]
    if exit_code:
        assert all(f["provider_index"] == row["provider_index"] for f in report["findings"])


def test_lint_invalid_database_has_empty_provider_list(tmp_path):
    report = invoke(tmp_path, "lint")
    assert report["exit_code"] == 2
    assert report["providers"] == []


@pytest.mark.parametrize("mutation", ["signature[1]='I'", "field[0]='x'", "module[0]='x'"])
def test_runtime_registration_text_cannot_be_verified_from_the_initializer(tmp_path, mutation):
    from .cli_helpers import build_guest, build_native

    (tmp_path / "native.c").write_text("""
typedef struct WASMExecEnv *wasm_exec_env_t;
typedef struct NativeSymbol { const char *symbol; void *func_ptr;
    const char *signature; void *attachment; } NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static int impl(wasm_exec_env_t env, int x) { return x; }
static char signature[]="(i)i", field[]="api", module[]="env";
static NativeSymbol table[]={{field, impl, signature, 0}};
void install(void) {
    CHANGE;
    wasm_runtime_register_natives(module, table, 1);
}
""".replace("CHANGE", mutation))
    guest = tmp_path / "guest.c"
    guest.write_text("extern int api(int); int run(void) { return api(1); }")
    build_native(tmp_path, compiler="clang")
    build_guest(guest, tmp_path, "wasm32")
    result = invoke(tmp_path)
    assert result["exit_code"] == 2
    assert result["imports"][0]["status"] == "unverified"


@pytest.mark.parametrize("signature", ["($)i", "(*)i", "(*~)i"])
@pytest.mark.parametrize(
    "body,expected",
    [
        ("return p[0];", 0),
        ("return *(unsigned *)p;", 1),
        ("return ((struct Packet *)p)->value;", 1),
        ("return *(unsigned *)p + *(short *)p;", 2),
    ],
)
def test_byte_signatures_cannot_hide_wider_native_access(tmp_path, signature, body, expected):
    from .cli_helpers import build_guest, build_native

    extra = ", unsigned n" if "~" in signature else ""
    length = ", sizeof(text)" if extra else ""
    guest = tmp_path / "guest.c"
    guest.write_text(f"""
extern int api(char *p{extra});
int run(void) {{ char text[8] = {{0}}; return api(text{length}); }}
""")
    (tmp_path / "native.c").write_text(f"""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {{ const char *symbol; void *func_ptr;
    const char *signature; void *attachment; }} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
struct Packet {{ unsigned value; }};
static int wrapper(wasm_exec_env_t env, char *p{extra}) {{ {body} }}
static NativeSymbol table[] = {{{{"api", wrapper, "{signature}", 0}}}};
void install(void) {{ wasm_runtime_register_natives("env", table, 1); }}
""")
    build_native(tmp_path, compiler="clang")
    build_guest(guest, tmp_path, "wasm32")
    report = invoke(tmp_path)
    assert report["exit_code"] == expected, report
    if expected:
        state = "unverified" if expected == 2 else "mismatch"
        assert report["imports"][0]["status"] == state
        assert any(f["path"].startswith("param[0]") for f in report["findings"])


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize("legacy,argument,code,expected", [
    (True, "float", "f", 1),
    (True, "double", "F", 0),
    (False, "float", "f", 0),
    (False, "double", "F", 1),
])
def test_promoted_parameter_in_old_style_definition(tmp_path, compiler, legacy, argument,
                                                   code, expected):
    from .cli_helpers import build_guest, build_native

    guest = tmp_path / "guest.c"
    guest.write_text(f"extern float api({argument}); float run(void) {{ return api(1); }}")
    definition = ("wrap(env, x) wasm_exec_env_t env; float x;" if legacy
                  else "wrap(wasm_exec_env_t env, float x)")
    (tmp_path / "native.c").write_text(f"""
typedef struct WASMExecEnv *wasm_exec_env_t;
typedef struct NativeSymbol {{ const char *symbol; void *func_ptr;
    const char *signature; void *attachment; }} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static float {definition} {{ return x; }}
static NativeSymbol table[] = {{{{"api", wrap, "({code})f", 0}}}};
void install(void) {{ wasm_runtime_register_natives("env", table, 1); }}
""")
    build_native(tmp_path, "-std=c11", compiler=compiler)
    build_guest(guest, tmp_path, "wasm32")
    for command in ("lint", "check"):
        report = invoke(tmp_path, command)
        assert report["exit_code"] == expected, report
        if expected:
            assert [(f["code"], f["path"]) for f in report["findings"]] == [
                ("WRAPPER_TYPE", "param[0]")
            ]


@pytest.mark.parametrize("native_param,native_result,exit_code,paths", [
    ("SVC_ON=1, SVC_OFF=3", "SVC_OK=0, SVC_ERR=1", 0, []),
    ("SVC_ON=2, SVC_OFF=3", "SVC_OK=0, SVC_ERR=1", 1, ["param[0]"]),
    ("SVC_ON=1, SVC_OFF=3", "SVC_OK=1, SVC_ERR=0", 1, ["result"]),
    ("SVC_LOW=1, SVC_HIGH=3", "SVC_OK=0, SVC_ERR=1", 2, ["param[0]"]),
    ("SVC_LOW=1, SVC_HIGH=3", "SVC_OK=0, SVC_ERR=2", 1, ["param[0]", "result"]),
])
def test_optional_scalar_enum_comparison(tmp_path, native_param, native_result, exit_code, paths):
    from .cli_helpers import build_guest, build_native

    guest = tmp_path / "guest.c"
    guest.write_text("""
enum Mode { DEMO_ON=1, DEMO_OFF=3 };
enum Status { DEMO_OK=0, DEMO_ERR=1 };
extern enum Status api(enum Mode, unsigned);
int run(void) { return api(DEMO_ON, 3); }
""")
    (tmp_path / "native.c").write_text(f"""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {{const char *symbol; void *func_ptr;
    const char *signature; void *attachment;}} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
enum Mode {{ {native_param} }};
enum Status {{ {native_result} }};
static enum Status wrap(wasm_exec_env_t env, enum Mode mode, int value) {{
    return mode == value ? SVC_OK : SVC_ERR;
}}
static NativeSymbol table[] = {{{{"api", wrap, "(ii)i", 0}}}};
void install(void) {{ wasm_runtime_register_natives("env", table, 1); }}
""")
    build_guest(guest, tmp_path, "wasm32")
    build_native(tmp_path)
    default = invoke(tmp_path)
    assert default["exit_code"] == 0 and "scalar_enums_checked" not in default["coverage"]
    report = invoke(tmp_path, "check", "--check-scalar-enums")
    assert report["exit_code"] == exit_code
    assert report["imports"][0]["scalar_enums"] == ["param[0]", "result"]
    assert report["coverage"]["scalar_enums_checked"] == 2
    assert [(f["code"], f["path"]) for f in report["findings"]] == [
        ("SCALAR_ENUM", path) for path in paths
    ]


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
@pytest.mark.parametrize("spelling,definition", [
    ("struct Packet", "struct Packet { TYPE value; };"),
    ("Packet", "typedef struct { TYPE value; } Packet;"),
])
@pytest.mark.parametrize("shadow", [False, True])
def test_local_record_cannot_be_measured_as_a_file_scope_namesake(
    tmp_path, compiler, spelling, definition, shadow
):
    from .cli_helpers import build_guest, build_native

    source = tmp_path / "guest.c"
    source.write_text("""
struct Packet { unsigned value; };
extern int api(struct Packet *);
int run(void) { struct Packet p = {1}; return api(&p); }
""")
    outer = definition.replace("TYPE", "unsigned")
    inner = definition.replace("TYPE", "unsigned long long") if shadow else ""
    (tmp_path / "native.c").write_text(f"""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {{const char *symbol; void *func_ptr;
    const char *signature; void *attachment;}} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
{outer}
static int wrap(wasm_exec_env_t env, void *p) {{
    {inner}
    return (({spelling} *)p)->value;
}}
static NativeSymbol table[] = {{{{"api", wrap, "(*)i", 0}}}};
void install(void) {{ wasm_runtime_register_natives("env", table, 1); }}
""")
    build_native(tmp_path, compiler=compiler)
    build_guest(source, tmp_path, "wasm32")
    report = invoke(tmp_path)
    assert report["exit_code"] == (2 if shadow else 0), report
    assert report["coverage"]["native_records_probed"] == (0 if shadow else 1)
    if shadow:
        assert any(f["code"] == "LAYOUT_EVIDENCE" and "scope" in f["message"]
                   for f in report["findings"])


@pytest.mark.parametrize("row", ['"api", wrap', '.symbol="api", .func_ptr=wrap',
                                 '"api", wrap, 0, 0'])
@pytest.mark.parametrize("parameter,expected", [("int", 0), ("long long", 1)])
def test_omitted_signature_has_the_same_scalar_abi_as_null(tmp_path, row, parameter, expected):
    from .cli_helpers import build_guest, build_native

    guest = tmp_path / "guest.c"
    guest.write_text("extern int api(int); int run(void) { return api(1); }")
    (tmp_path / "native.c").write_text(f"""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {{const char *symbol; void *func_ptr;
    const char *signature; void *attachment;}} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static int wrap(wasm_exec_env_t env, {parameter} x) {{ return x; }}
static NativeSymbol table[] = {{{{{row}}}}};
void install(void) {{ wasm_runtime_register_natives("env", table, 1); }}
""")
    build_guest(guest, tmp_path, "wasm32")
    build_native(tmp_path)
    assert invoke(tmp_path)["exit_code"] == expected
    lint = invoke(tmp_path, "lint")
    assert lint["exit_code"] == 2
    assert [f["code"] for f in lint["findings"]] == ["MISSING_SIGNATURE"]
