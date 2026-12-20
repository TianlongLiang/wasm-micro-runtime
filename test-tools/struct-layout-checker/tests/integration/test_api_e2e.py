"""Check available C sources against actual linked Wasm import types."""

import json
import shutil
import subprocess
import sys

import pytest

from ..paths import TOOL_DIR
from .cli_helpers import (
    NATIVE_API,
    SAMPLE,
    build_api,
    build_guest,
    build_native,
    build_sample,
    invoke,
)


@pytest.mark.parametrize(
    "script,option",
    [
        (TOOL_DIR / "main.py", "check"),
        (SAMPLE / "prepare_sample.py", "--short-enums"),
    ],
)
def test_cli_help_from_outside_tool_directory(tmp_path, script, option):
    proc = subprocess.run(
        [sys.executable, "-E", "-S", script, "--help"], cwd=tmp_path, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr
    assert option in proc.stdout


def test_matching_c_build_and_database_paths(tmp_path):
    build_sample(tmp_path)
    assert invoke(tmp_path, "lint")["exit_code"] == 0
    result = invoke(tmp_path)
    assert result["exit_code"] == 0, result["findings"]
    assert result["coverage"]["providers"] == 3
    assert result["coverage"]["imports"] == result["coverage"]["verified"] == 3
    assert all(i["provider_complete"] for i in result["imports"])
    assert result["coverage"]["records_checked"] == 2
    assert (
        invoke(tmp_path, native_db=tmp_path, guest_db=tmp_path / "guest_commands.json")["exit_code"]
        == 0
    )
    database = tmp_path / "compile_commands.json"
    commands = json.loads(database.read_text())
    commands[0]["arguments"].remove("--target=x86_64-linux-gnu")
    database.write_text(json.dumps(commands))
    assert invoke(tmp_path)["exit_code"] == 0


@pytest.mark.parametrize(
    "mutation,code,path",
    [
        ("guest", "IMPORT_TYPE", "param[0]"),
        ("signature", "IMPORT_TYPE", "param[0]"),
        ("wrapper", "WRAPPER_TYPE", "param[0]"),
        ("short", "LAYOUT", "param[0].status"),
        ("wide_enum", "LAYOUT_ENUM", "param[0].status"),
        ("32bit", "LAYOUT", "param[0].info.serial"),
        ("missing", "MISSING_PROVIDER", ""),
    ],
)
def test_independent_drift(tmp_path, mutation, code, path):
    build_sample(tmp_path, mutation)
    result = invoke(tmp_path)
    assert result["exit_code"] == 1, result["findings"]
    assert any(
        item["code"].startswith(code) and item["path"] == path for item in result["findings"]
    ), result["findings"]


def test_erased_pointee_remains_unverified(tmp_path):
    build_sample(tmp_path, "opaque")
    result = invoke(tmp_path)
    assert result["exit_code"] == 2, result["findings"]
    assert any(f["code"] == "MEMORY_ROLE" for f in result["findings"])


@pytest.mark.parametrize(
    "problem",
    ["missing_database", "missing_source", "no_declarations", "cpp", "duplicate", "wrong_target"],
)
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
    proc = subprocess.run(
        [sys.executable, TOOL_DIR / "main.py", "lint", "--timeout", value],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2
    assert "--timeout" in proc.stderr
    assert "Traceback" not in proc.stderr


def test_invalid_timeout_environment_is_reported_as_input(tmp_path, monkeypatch):
    monkeypatch.setenv("WAMR_API_TIMEOUT", "nan")
    result = invoke(tmp_path, "lint")
    assert result["exit_code"] == 2
    assert "positive finite" in result["findings"][0]["message"]


@pytest.mark.parametrize(
    "mutation,status,exit_code", [(None, "verified", 0), ("wrapper", "mismatch", 1)]
)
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
    (tmp_path / "native.c").write_text(
        NATIVE_API
        + """
static int impl(wasm_exec_env_t env, int x) { return x; }
static char signature[]="(i)i", field[]="api", module[]="env";
static NativeSymbol table[]={{field, impl, signature, 0}};
void install(void) {
    CHANGE;
    wasm_runtime_register_natives(module, table, 1);
}
""".replace("CHANGE", mutation)
    )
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
    extra = ", unsigned n" if "~" in signature else ""
    length = ", sizeof(text)" if extra else ""
    guest = f"""
extern int api(char *p{extra});
int run(void) {{ char text[8] = {{0}}; return api(text{length}); }}
"""
    wrapper = f"""
struct Packet {{ unsigned value; }};
static int wrap(wasm_exec_env_t env, char *p{extra}) {{ {body} }}
"""
    build_api(tmp_path, guest, wrapper, signature, compiler="clang")
    assert invoke(tmp_path)["exit_code"] == 0
    report = invoke(tmp_path, "check", "--implementation")
    assert report["exit_code"] == expected, report
    if expected:
        state = "unverified" if expected == 2 else "mismatch"
        assert report["imports"][0]["status"] == state
        assert any(f["path"].startswith("param[0]") for f in report["findings"])


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize(
    "legacy,argument,code,expected",
    [
        (True, "float", "f", 1),
        (True, "double", "F", 0),
        (False, "float", "f", 0),
        (False, "double", "F", 1),
    ],
)
def test_promoted_parameter_in_old_style_definition(
    tmp_path, compiler, legacy, argument, code, expected
):
    guest = f"extern float api({argument}); float run(void) {{ return api(1); }}"
    definition = (
        "wrap(env, x) wasm_exec_env_t env; float x;"
        if legacy
        else "wrap(wasm_exec_env_t env, float x)"
    )
    wrapper = f"static float {definition} {{ return x; }}"
    build_api(tmp_path, guest, wrapper, f"({code})f", compiler=compiler, flags=("-std=c11",))
    for command in ("lint", "check"):
        report = invoke(tmp_path, command)
        assert report["exit_code"] == expected, report
        if expected:
            assert [(f["code"], f["path"]) for f in report["findings"]] == [
                ("WRAPPER_TYPE", "param[0]")
            ]


@pytest.mark.parametrize(
    "native_param,native_result,exit_code,paths",
    [
        ("SVC_ON=1, SVC_OFF=3", "SVC_OK=0, SVC_ERR=1", 0, []),
        ("SVC_ON=2, SVC_OFF=3", "SVC_OK=0, SVC_ERR=1", 1, ["param[0]"]),
        ("SVC_ON=1, SVC_OFF=3", "SVC_OK=1, SVC_ERR=0", 1, ["result"]),
        ("SVC_LOW=1, SVC_HIGH=3", "SVC_OK=0, SVC_ERR=1", 2, ["param[0]"]),
        ("SVC_LOW=1, SVC_HIGH=3", "SVC_OK=0, SVC_ERR=2", 1, ["param[0]", "result"]),
    ],
)
def test_optional_scalar_enum_comparison(tmp_path, native_param, native_result, exit_code, paths):
    guest = """
enum Mode { DEMO_ON=1, DEMO_OFF=3 };
enum Status { DEMO_OK=0, DEMO_ERR=1 };
extern enum Status api(enum Mode, unsigned);
int run(void) { return api(DEMO_ON, 3); }
"""
    wrapper = f"""
enum Mode {{ {native_param} }};
enum Status {{ {native_result} }};
static enum Status wrap(wasm_exec_env_t env, enum Mode mode, int value) {{
    return mode == value ? SVC_OK : SVC_ERR;
}}
"""
    build_api(tmp_path, guest, wrapper, "(ii)i")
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
@pytest.mark.parametrize(
    "spelling,definition",
    [
        ("struct Packet", "struct Packet { TYPE value; };"),
        ("Packet", "typedef struct { TYPE value; } Packet;"),
    ],
)
@pytest.mark.parametrize("shadow", [False, True])
def test_local_record_cannot_be_measured_as_a_file_scope_namesake(
    tmp_path, compiler, spelling, definition, shadow
):
    guest = """
struct Packet { unsigned value; };
extern int api(struct Packet *);
int run(void) { struct Packet p = {1}; return api(&p); }
"""
    outer = definition.replace("TYPE", "unsigned")
    inner = definition.replace("TYPE", "unsigned long long") if shadow else ""
    wrapper = f"""
{outer}
static int wrap(wasm_exec_env_t env, void *p) {{
    {inner}
    return (({spelling} *)p)->value;
}}
"""
    build_api(tmp_path, guest, wrapper, "(*)i", compiler=compiler)
    interface = invoke(tmp_path)
    assert interface["exit_code"] == 2
    assert interface["coverage"]["native_records_probed"] == 0
    report = invoke(tmp_path, "check", "--implementation")
    assert report["exit_code"] == (2 if shadow else 0), report
    assert report["coverage"]["native_records_probed"] == (0 if shadow else 1)
    if shadow:
        assert any(
            f["code"] == "LAYOUT_EVIDENCE" and "scope" in f["message"] for f in report["findings"]
        )


@pytest.mark.parametrize(
    "row", ['"api", wrap', '.symbol="api", .func_ptr=wrap', '"api", wrap, 0, 0']
)
@pytest.mark.parametrize("parameter,expected", [("int", 0), ("long long", 1)])
def test_omitted_signature_has_the_same_scalar_abi_as_null(tmp_path, row, parameter, expected):
    guest = tmp_path / "guest.c"
    guest.write_text("extern int api(int); int run(void) { return api(1); }")
    (tmp_path / "native.c").write_text(
        NATIVE_API
        + f"""
static int wrap(wasm_exec_env_t env, {parameter} x) {{ return x; }}
static NativeSymbol table[] = {{{{{row}}}}};
void install(void) {{ wasm_runtime_register_natives("env", table, 1); }}
"""
    )
    build_guest(guest, tmp_path, "wasm32")
    build_native(tmp_path)
    assert invoke(tmp_path)["exit_code"] == expected
    lint = invoke(tmp_path, "lint")
    assert lint["exit_code"] == 2
    assert [f["code"] for f in lint["findings"]] == ["MISSING_SIGNATURE"]


@pytest.mark.parametrize("mutation", [None, "wrapper"])
def test_unknown_override_defers_even_a_known_provider(tmp_path, mutation):
    build_sample(tmp_path, mutation)
    host = tmp_path / "native.c"
    host.write_text(
        host.read_text().replace(
            "sizeof(native_symbols) / sizeof(native_symbols[0]));",
            """sizeof(native_symbols) / sizeof(native_symbols[0]));
    unsigned n = 2;
    n -= 1;
    wasm_runtime_register_natives("env", native_symbols, n);""",
        )
    )
    report = invoke(tmp_path)
    assert report["coverage"]["providers"] == 3
    assert report["exit_code"] == 2
    assert all(not i["provider_complete"] for i in report["imports"])
    assert all(i["status"] == "unverified" for i in report["imports"])
    assert {"PROVIDER_DYNAMIC", "PROVIDER_UNRESOLVED"} <= {f["code"] for f in report["findings"]}
    assert all(f["status"] != "mismatch" for f in report["findings"])


@pytest.mark.parametrize("module", ['"port"', '"env"', "unknown_name()"])
@pytest.mark.parametrize("mutation", [None, "wrapper", "short"])
def test_unresolved_registration_scopes_candidate_comparisons(tmp_path, module, mutation):
    build_sample(tmp_path, mutation)
    source = tmp_path / "native.c"
    text = source.read_text().replace(
        "void register_app", "extern const char *unknown_name(void);\nvoid register_app"
    )
    text = text.replace(
        "sizeof(native_symbols) / sizeof(native_symbols[0]));",
        "sizeof(native_symbols) / sizeof(native_symbols[0]));\n"
        "unsigned n=3; n-=1; wasm_runtime_register_natives(" + module + ", native_symbols, n);",
    )
    source.write_text(text)
    report = invoke(tmp_path)
    complete = module == '"port"'
    assert all(i["provider_complete"] == complete for i in report["imports"])
    assert report["exit_code"] == (1 if complete and mutation else 2)
    candidates = [f for f in report["findings"] if f.get("candidate_provider")]
    if not complete and mutation:
        assert candidates
        if mutation == "short":
            assert any(f["code"] == "LAYOUT" for f in candidates)
            assert report["coverage"]["records_checked"] == 0
        assert all(f["status"] == "unverified" for f in candidates)
        assert any(f["candidate_status"] == "mismatch" for f in candidates)
        assert all(f["candidate_provider"]["table"] == "native_symbols" for f in candidates)
    if complete:
        assert not candidates
        assert not any(
            f["code"] == "PROVIDER_UNRESOLVED" for f in report["findings"] if f.get("field")
        )
    gap = next(f for f in report["findings"] if f["code"] == "PROVIDER_DYNAMIC")
    assert gap["registration_module"] == (
        "port" if complete else "env" if module == '"env"' else None
    )


def test_opaque_getter_keeps_unknown_side_effects_global(tmp_path):
    build_sample(tmp_path)
    source = tmp_path / "native.c"
    text = source.read_text().replace(
        "void register_app", "extern unsigned opaque_get(NativeSymbol **);\nvoid register_app"
    )
    text = text.replace(
        "sizeof(native_symbols) / sizeof(native_symbols[0]));",
        "sizeof(native_symbols) / sizeof(native_symbols[0]));\n"
        "NativeSymbol *p; unsigned n=opaque_get(&p); "
        'wasm_runtime_register_natives("port",p,n);',
    )
    source.write_text(text)
    report = invoke(tmp_path)
    assert report["exit_code"] == 2
    assert all(not i["provider_complete"] for i in report["imports"])
    assert all(i["status"] == "unverified" for i in report["imports"])
    assert any(f.get("registration_module") == "port" for f in report["findings"])
    assert any(
        f["code"] == "PROVIDER_UNRESOLVED"
        and "field" not in f
        and f.get("registration_module") is None
        for f in report["findings"]
    )
