"""The native extractor must consume compiled declarations, including macros."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


def extractor():
    path = os.environ.get("WAMR_API_EXTRACTOR") or shutil.which("wamr-api-extract")
    if not path:
        pytest.fail("Build extractor and set WAMR_API_EXTRACTOR")
    return path


def extract(tmp_path, text, mode="native", flags=()):
    source = tmp_path / "fixture.c"
    source.write_text(text)
    result = subprocess.run(
        [extractor(), mode, str(source), "--", "-std=c11", *flags],
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


PRELUDE = """
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {
    const char *symbol; void *func_ptr; const char *signature; void *attachment;
} NativeSymbol;
typedef struct { unsigned value; float matrix[2][3]; } Payload;
static int wrapper(wasm_exec_env_t env, const Payload *p, unsigned n) { return 0; }
"""


REGISTRATION = PRELUDE + """
static NativeSymbol table[] = {{"api", wrapper, "(*~)i", 0}};
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
"""


def test_macro_designated_cast_and_canonical_pointee(tmp_path):
    facts = extract(tmp_path, PRELUDE + """
#define REG(name, func, sig) { name, (void *)&func, sig, 0 }
static NativeSymbol table[] = {
    REG("hello" "_api", wrapper, "(*~)i"),
    {.attachment = &table, .signature = 0, .func_ptr = wrapper, .symbol = "null"},
};
static struct { const char *a; void *b; const char *c; void *d; } unrelated[] = {
    {"fake", wrapper, "(*~)i", 0}
};
""")
    assert len(facts["tables"]) == 1
    rows = facts["tables"][0]["rows"]
    assert [row["name"] for row in rows] == ["hello_api", "null"]
    assert rows[1]["signature"] is None
    assert rows[1]["signature_state"] == "null"
    function = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert rows[0]["function"] == function["name"]
    pointer = function["params"][1]
    assert pointer["kind"] == "pointer"
    assert pointer["pointee"]["kind"] == "record"
    assert pointer["pointee"]["const"]
    record = next(r for r in facts["records"] if r["id"] == pointer["pointee"]["record"])
    assert record["fields"][1]["type"]["count"] == 2
    assert record["fields"][1]["type"]["element"]["count"] == 3
    assert record["fields"][1]["type"]["element"]["element"]["kind"] == "float"
    assert ":" in rows[0]["location"]


def test_guest_import_attributes_and_independent_record(tmp_path):
    facts = extract(tmp_path, """
typedef struct Data { unsigned value; } Data;
__attribute__((import_module("module_x"), import_name("api_x")))
extern int imported(Data *p);
int use(Data *p) { return imported(p); }
""", mode="guest", flags=("--target=wasm32-unknown-unknown",))
    item = next(f for f in facts["functions"] if f["name"] == "imported")
    assert item["module"] == "module_x"
    assert item["field"] == "api_x"
    assert item["params"][0]["pointee"]["kind"] == "record"
    assert facts["target"].startswith("wasm32")


def test_registration_calls_and_getter_facts(tmp_path):
    facts = extract(tmp_path, REGISTRATION + """
extern int wasm_runtime_register_natives_raw(const char *, NativeSymbol *, unsigned);
unsigned get_apis(NativeSymbol **out) { *out = table; return sizeof(table)/sizeof(table[0]); }
void init(void) {
    NativeSymbol *apis;
    unsigned count = get_apis(&apis);
    wasm_runtime_register_natives("module_x", apis, count);
    wasm_runtime_register_natives_raw("raw", table, 1);
}
""")
    assert any(g["function_name"] == "get_apis" for g in facts["getters"])
    assert [r["module"] for r in facts["registration_calls"]] == ["module_x", "raw"]
    assert facts["registration_calls"][1]["mode"] == "raw"


def test_parse_errors_fail_without_partial_json(tmp_path):
    source = tmp_path / "broken.c"
    source.write_text("struct Broken { syntax ! };")
    result = subprocess.run([extractor(), "native", str(source), "--"], capture_output=True, text=True)
    assert result.returncode != 0
    assert not result.stdout.strip()


def test_runtime_init_and_plugin_getter(tmp_path):
    facts = extract(tmp_path, PRELUDE + """
static NativeSymbol table[] = {{"api", wrapper, "(*~)i", 0}};
typedef struct {
    const char *native_module_name;
    NativeSymbol *native_symbols;
    unsigned n_native_symbols;
} RuntimeInitArgs;
extern int wasm_runtime_full_init(RuntimeInitArgs *);
NativeSymbol *get_symbols(unsigned *count) { *count=1; return table; }
unsigned get_plugin(char **module, NativeSymbol **out) {
    *module = "plugin"; *out = table; return 1;
}
int main(void) {
    unsigned count;
    NativeSymbol *symbols=get_symbols(&count);
    RuntimeInitArgs args;
    args.native_symbols=symbols;
    args.native_module_name="env";
    args.n_native_symbols=count;
    return !wasm_runtime_full_init(&args);
}
""")
    registration = facts["registration_calls"][0]
    assert registration["module"] == "env"
    assert registration["getter"] == "get_symbols"
    assert registration["caller"] == "main"
    getters = {g["function"]: g for g in facts["getters"]}
    assert getters["get_symbols"]["count"] == 1
    assert getters["get_symbols"]["table"] == "table"
    assert getters["get_plugin"]["module"] == "plugin"


def test_header_typedef_and_feature_branches(tmp_path):
    header = tmp_path / "api.h"
    header.write_text("typedef struct Packet { unsigned data[4]; } Packet;\n"
                      "extern int api(void *, const Packet *);\n")
    source = PRELUDE + """
#include "api.h"
#define REG(func) {#func, (void *)func, "(*)i", 0}
static NativeSymbol table[] = {
    REG(api),
#ifdef EXTRA
    {"additional", api, "(*)i", 0},
#endif
};
"""
    normal = extract(tmp_path, source)
    extra = extract(tmp_path, source, flags=("-DEXTRA",))
    assert len(normal["tables"][0]["rows"]) == 1
    assert len(extra["tables"][0]["rows"]) == 2
    assert str(header) in normal["dependencies"]
    api = next(f for f in normal["functions"] if f["name"] == "api")
    assert api["params"][1]["pointee"]["kind"] == "record"


def test_empty_signature_and_implicit_rows_remain_visible(tmp_path):
    facts = extract(tmp_path, PRELUDE + """
static const char empty_signature[] = "";
static NativeSymbol table[3] = {
    {"empty", wrapper, empty_signature, 0},
    {"literal", wrapper, "", 0}
};
""")
    rows = facts["tables"][0]["rows"]
    assert len(rows) == 3
    assert rows[0]["signature"] == ""
    assert rows[0]["signature_state"] == "empty"
    assert rows[1]["signature"] == ""
    assert rows[2]["reason"]


def test_conditional_providers_require_evidence(tmp_path):
    facts = extract(tmp_path, REGISTRATION + """
void init(int dynamic) {
    unsigned count = 1;
    if (dynamic) wasm_runtime_register_natives("dynamic", table, count);
    if (count > 0 && !wasm_runtime_register_natives("guarded", table, count)) return;
    if (!wasm_runtime_register_natives("direct", table, count)) return;
}
""")
    calls = {c["module"]: c for c in facts["registration_calls"]}
    assert calls["dynamic"]["conditional"] and not calls["dynamic"]["count_guard"]
    assert calls["guarded"]["conditional"] and calls["guarded"]["count_guard"]
    assert not calls["direct"]["conditional"]


def test_dynamic_tables_and_counts_cannot_use_initial_values(tmp_path):
    facts = extract(tmp_path, REGISTRATION + """
void init(int dynamic) {
    unsigned count = 1;
    if (dynamic) count = 0;
    table[0].signature = "(ii)i";
    wasm_runtime_register_natives("env", table, count);
}
""")
    assert facts["tables"][0]["dynamic"]
    assert facts["registration_calls"][0]["unresolved"]


@pytest.mark.parametrize("signature", ["get_signature()", "cyclic"])
def test_unresolved_signature_stays_distinct_from_null(tmp_path, signature):
    facts = extract(tmp_path, PRELUDE + """
extern const char *get_signature(void);
void init(void) {
    const char *cyclic = (const char *)&cyclic;
    NativeSymbol table[] = {{"api", wrapper, SIGNATURE, 0}};
}
""".replace("SIGNATURE", signature))
    row = facts["tables"][0]["rows"][0]
    assert not row["signature_known"]
    assert row["signature_state"] == "unresolved"


def test_oversized_getter_count_requires_more_evidence(tmp_path):
    facts = extract(tmp_path, REGISTRATION + """
NativeSymbol *get_symbols(unsigned __int128 *count) {
    *count = (unsigned __int128)1 << 100;
    return table;
}
""")
    assert facts["getters"][0]["count"] is None


def test_overloads_keep_selected_declaration_identity(tmp_path):
    facts = extract(tmp_path, """
typedef void *wasm_exec_env_t;
struct NativeSymbol {
    const char *symbol; void *func_ptr; const char *signature; void *attachment;
};
int overloaded(wasm_exec_env_t, int);
int overloaded(wasm_exec_env_t, long long);
static NativeSymbol table[] = {
    {"int", (void *)(int (*)(wasm_exec_env_t,int))overloaded, "(i)i", 0},
    {"long", (void *)(int (*)(wasm_exec_env_t,long long))overloaded, "(I)i", 0}
};
""", flags=("-x", "c++", "-std=c++17"))
    functions = {f["id"]: f for f in facts["functions"] if f["name"] == "overloaded"}
    rows = facts["tables"][0]["rows"]
    assert len(functions) == 2
    assert functions[rows[0]["function_id"]]["params"][1]["size"] == 4
    assert functions[rows[1]["function_id"]]["params"][1]["size"] == 8


def test_nondefault_calling_convention_remains_visible(tmp_path):
    facts = extract(tmp_path, """
typedef void *wasm_exec_env_t;
__attribute__((ms_abi)) int unusual(wasm_exec_env_t, int);
""", flags=("--target=x86_64-linux-gnu",))
    assert facts["functions"][0]["calling_convention"] == "unsupported"


def test_effective_feature_macros_come_from_preprocessor(tmp_path):
    facts = extract(tmp_path, PRELUDE + """
#undef WASM_ENABLE_REF_TYPES
#define WASM_ENABLE_REF_TYPES (0U)
#define WASM_ENABLE_GC WASM_ENABLE_REF_TYPES
#define WASM_ENABLE_STRINGREF (1 + 1)
""", flags=("-DWASM_ENABLE_REF_TYPES=1",))
    assert facts["feature_macros"] == {
        "WASM_ENABLE_REF_TYPES": 0,
        "WASM_ENABLE_GC": 0,
        "WASM_ENABLE_STRINGREF": None,
    }


def test_real_core_tables(tmp_path):
    """Pin discovery to this revision's actual enabled table inventory."""
    root = Path(__file__).resolve().parents[3]
    build = tmp_path / "linux"
    result = subprocess.run([
        "cmake", "-G", "Unix Makefiles", "-S", str(root / "product-mini/platforms/linux"),
        "-B", str(build), "-DCMAKE_C_COMPILER=gcc", "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        "-DWAMR_BUILD_SIMD=0", "-DWAMR_BUILD_LIBC_BUILTIN=1", "-DWAMR_BUILD_LIBC_WASI=1",
        "-DWAMR_BUILD_LIB_PTHREAD=1", "-DWAMR_CHECK_STRUCT_LAYOUT=OFF",
    ], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    from extract import read_units
    database = build / "compile_commands.json"
    wanted = {"libc_builtin_wrapper.c": 52, "libc_wasi_wrapper.c": 94, "lib_pthread_wrapper.c": 22}
    sources = [row["file"] for row in json.loads(database.read_text())
               if Path(row["file"]).name in wanted]
    assert len(sources) == 3
    units = read_units({"database": str(database), "sources": sources,
                        "target": "x86_64-linux-gnu"}, "native")
    for unit in units:
        table = unit["tables"][0]
        assert len(table["rows"]) == wanted[Path(unit["source"]).name]
        assert unit["getters"][0]["count"] == len(table["rows"])
    wasi = next(u for u in units if Path(u["source"]).name == "libc_wasi_wrapper.c")
    row = next(r for r in wasi["tables"][0]["rows"] if r["name"] == "fd_read")
    assert row["function"] == "wasi_fd_read"
    fn = next(f for f in wasi["functions"] if f["name"] == "wasi_fd_read")
    assert fn["params"][2]["pointee"]["kind"] == "record"
    assert "iovec_app" in fn["params"][2]["pointee"]["canonical"]
