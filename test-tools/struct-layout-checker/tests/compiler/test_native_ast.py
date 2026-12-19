"""The native extractor must consume compiled declarations, including macros."""
import subprocess

import pytest

from utils.compiler.llvm import extractor
from ..paths import ROOT, TOOL_DIR

from ..ast_helpers import extract


def test_local_extractor_from_another_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("WAMR_API_EXTRACTOR", raising=False)
    monkeypatch.setenv("PATH", "")
    assert extractor() == str(TOOL_DIR / "build/wamr-api-extract")


def test_replay_never_ignores_unknown_target_flags(tmp_path):
    with pytest.raises(ValueError, match="unknown argument"):
        extract(tmp_path, "int f(void);", flags=("-arcv2em",))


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
    assert any(g["function"] == "get_apis" for g in facts["getters"])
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


def test_runtime_init_with_elided_pool_braces(tmp_path):
    facts = extract(tmp_path, """
#include "wasm_export.h"
static char pool[4096];
static int api(wasm_exec_env_t env, int value) { return value; }
static NativeSymbol symbols[] = {{"api", api, "(i)i", 0}};
int init(void) {
    RuntimeInitArgs args = {Alloc_With_Pool, pool, sizeof(pool), "env", symbols, 1};
    return wasm_runtime_full_init(&args);
}
""", flags=("-I" + str(ROOT / "core/iwasm/include"),))
    call, = facts["registration_calls"]
    assert (call["module"], call["table"], call["count"]) == ("env", "symbols", 1)
    assert not call["unresolved"]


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
    assert row["signature_state"] == "unresolved"


def test_oversized_getter_count_requires_more_evidence(tmp_path):
    facts = extract(tmp_path, REGISTRATION + """
NativeSymbol *get_symbols(unsigned __int128 *count) {
    *count = (unsigned __int128)1 << 100;
    return table;
}
""")
    assert facts["getters"][0]["count"] is None


def test_wide_getter_expression_with_small_count(tmp_path):
    facts = extract(tmp_path, REGISTRATION + """
NativeSymbol *get_symbols(unsigned __int128 *count) {
    *count = ((unsigned __int128)1 << 100) >> 100;
    return table;
}
""")
    assert facts["getters"][0]["count"] == 1


def test_cpp_inputs_are_rejected(tmp_path):
    source = tmp_path / "fixture.cpp"
    source.write_text("int function(int value) { return value; }")
    result = subprocess.run([extractor(), "native", str(source), "--", "-std=c++17"],
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "accepts C sources only" in result.stderr
    assert not result.stdout.strip()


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


def test_real_core_tables(linux_wrappers):
    wanted = {"libc_builtin_wrapper.c": 52, "libc_wasi_wrapper.c": 94, "lib_pthread_wrapper.c": 22}
    for name, count in wanted.items():
        unit = linux_wrappers[name]
        assert len(unit["tables"][0]["rows"]) == unit["getters"][0]["count"] == count
    wasi = linux_wrappers["libc_wasi_wrapper.c"]
    row = next(r for r in wasi["tables"][0]["rows"] if r["name"] == "fd_read")
    assert row["function"] == "wasi_fd_read"
    fn = next(f for f in wasi["functions"] if f["name"] == "wasi_fd_read")
    assert fn["params"][2]["pointee"]["kind"] == "record"
    assert "iovec_app" in fn["params"][2]["pointee"]["canonical"]


@pytest.mark.parametrize(
    "call,expected",
    [
        ("wasm_runtime_full_init(input);", "dynamic"),
        ("wasm_runtime_full_init(&args);", "static"),
        ("RuntimeInitArgs *alias = &args; wasm_runtime_full_init(alias);", "static"),
        (
            "RuntimeInitArgs *alias = &args; alias->n_native_symbols=0; "
            "wasm_runtime_full_init(&args);",
            "empty",
        ),
        (
            "RuntimeInitArgs *alias = &args; if (input) alias = input; "
            "wasm_runtime_full_init(alias);",
            "dynamic",
        ),
        (
            "RuntimeInitArgs *alias = &args; update(alias); wasm_runtime_full_init(&args);",
            "dynamic",
        ),
        ("args = *input; wasm_runtime_full_init(&args);", "dynamic"),
        ("RuntimeInitArgs empty = {0}; wasm_runtime_full_init(&empty);", "empty"),
        (
            "RuntimeInitArgs empty; __builtin_memset(&empty, 0, sizeof(empty)); "
            "wasm_runtime_full_init(&empty);",
            "empty",
        ),
    ],
)
def test_full_init_preserves_unknown_inputs_and_traces_local_aliases(tmp_path, call, expected):
    from utils.checks.bindings import providers

    unit = extract(
        tmp_path,
        REGISTRATION
        + """
typedef struct {
    const char *native_module_name;
    NativeSymbol *native_symbols;
    unsigned n_native_symbols;
} RuntimeInitArgs;
extern int wasm_runtime_full_init(RuntimeInitArgs *);
extern void update(RuntimeInitArgs *);
void start(RuntimeInitArgs *input) {
    RuntimeInitArgs args = {"port", table, 1};
    wasm_runtime_register_natives("env", table, 1);
    CALL
}
""".replace("CALL", call),
    )
    rows, errors = providers([unit])
    assert [r["module"] for r in rows] == (["env", "port"] if expected == "static" else ["env"])
    assert [e["code"] for e in errors] == (["PROVIDER_DYNAMIC"] if expected == "dynamic" else [])


@pytest.mark.parametrize("value,valid", [("1", True), ("-1", False), ("2", False)])
def test_full_init_accepts_only_in_range_signed_getter_counts(tmp_path, value, valid):
    from utils.checks.bindings import providers

    facts = extract(tmp_path, REGISTRATION + """
typedef struct {
    const char *native_module_name;
    NativeSymbol *native_symbols;
    unsigned n_native_symbols;
} RuntimeInitArgs;
extern int wasm_runtime_full_init(RuntimeInitArgs *);
static NativeSymbol *get_symbols(int *count) {
    *count = COUNT;
    return table;
}
void start(void) {
    RuntimeInitArgs init = {0};
    int count;
    init.native_symbols = get_symbols(&count);
    init.n_native_symbols = count;
    init.native_module_name = "env";
    wasm_runtime_full_init(&init);
}
""".replace("COUNT", value))
    rows, errors = providers([facts])
    assert bool(rows) == valid
    assert bool(errors) != valid


@pytest.mark.parametrize("attribute,option,expected", [
    ("", "-mregparm=0", "c"),
    ("__attribute__((regparm(3)))", "-mregparm=0", "unsupported"),
    ("", "-mregparm=3", "unsupported"),
    ("__attribute__((regparm(0)))", "-mregparm=3", "c"),
])
def test_x86_register_parameter_abi_is_not_the_default_c_trampoline(
    tmp_path, attribute, option, expected
):
    from utils.checks.bindings import providers
    from utils.checks.signatures import check_wrapper

    source = REGISTRATION.replace("static int wrapper", f"static int {attribute} wrapper") + """
    void start(void) { wasm_runtime_register_natives("env", table, 1); }
    """
    facts = extract(tmp_path, source, flags=("-m32", option))
    rows, errors = providers([facts])
    assert not errors and len(rows) == 1
    assert rows[0]["function"]["calling_convention"] == expected
    assert [f["code"] for f in check_wrapper(rows[0])] == (
        ["WRAPPER_ABI"] if expected == "unsupported" else []
    )


def test_bit_precise_integer_storage_is_not_an_ordinary_abi_slot(tmp_path):
    from utils.checks.signatures import check_wrapper

    facts = extract(tmp_path, """
typedef void *wasm_exec_env_t;
typedef unsigned _BitInt(17) Small;
Small wrap(wasm_exec_env_t env, Small n) { return n; }
""")
    function = next(f for f in facts["functions"] if f["name"] == "wrap")
    assert function["params"][1]["size"] == 4
    issues = check_wrapper({"signature": "(i)i", "function": function})
    assert [(f["path"], f["status"]) for f in issues] == [
        ("param[0]", "unverified"), ("result", "unverified")
    ]


def test_truncated_guest_address_cannot_establish_a_facade(tmp_path):
    facts = extract(tmp_path, """
__attribute__((import_module("env"), import_name("api"))) extern int raw(unsigned);
int wrap(int *p) { return raw((unsigned _BitInt(17))(unsigned)p); }
""", mode="guest", flags=("--target=wasm32-unknown-unknown",))
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrap")
    assert "forwarding_import" not in wrapper


def test_old_style_integer_promotions_apply_only_to_the_call_boundary(tmp_path):
    facts = extract(tmp_path, """
typedef void *wasm_exec_env_t;
int legacy(env, x, y, z)
    wasm_exec_env_t env; unsigned short x; char y; _Bool z;
{ return x + y + z; }
int modern(wasm_exec_env_t env, unsigned short x, char y, _Bool z)
{ return x + y + z; }
""", flags=("--target=x86_64-linux-gnu",))
    parameters = {f["name"]: f["params"][1:] for f in facts["functions"]}
    assert [p["canonical"] for p in parameters["legacy"]] == ["int"] * 3
    assert [p["size"] for p in parameters["modern"]] == [2, 1, 1]


@pytest.mark.parametrize("body", [
    "if (enabled) { int ok = CALL; (void)ok; }",
    "while (enabled--) { int ok = CALL; (void)ok; }",
    "switch (enabled) { case 1: { int ok = CALL; (void)ok; } }",
    "if (!n != 0) CALL;",
    "if (-n > 0) CALL;",
    "if ((unsigned char)n != 0) CALL;",
    "if (n != 0) wasm_runtime_register_natives(\"env\", table, !n);",
])
def test_registration_guard_needs_the_unchanged_count(tmp_path, body):
    from utils.checks.bindings import providers

    call = 'wasm_runtime_register_natives("env", table, n)'
    facts = extract(tmp_path, REGISTRATION + "void reg(int enabled) { int n = 1;"
                    + body.replace("CALL", call) + "}")
    rows, issues = providers([facts])
    assert not rows
    assert [f["code"] for f in issues] == ["PROVIDER_DYNAMIC"]


@pytest.mark.parametrize("guard", ["", "if (n > 0)", "if ((unsigned long)n != 0)"])
def test_registration_initializer_keeps_valid_guards(tmp_path, guard):
    from utils.checks.bindings import providers

    facts = extract(tmp_path, REGISTRATION + f"""
void reg(void) {{
    unsigned n = 1;
    {guard} {{ int ok = wasm_runtime_register_natives("env", table, n); (void)ok; }}
}}
""")
    rows, issues = providers([facts])
    assert not issues and [r["field"] for r in rows] == ["api"]
    assert facts["registration_calls"][0]["count_guard"] == bool(guard)


@pytest.mark.parametrize("expression,active", [
    ("sizeof(CALL)", False),
    ("__builtin_constant_p(CALL)", False),
    ("_Generic(CALL, int: 1, default: 0)", False),
    ("_Generic(1, int: 0, default: CALL)", False),
    ("_Generic(1, int: CALL, default: 0)", True),
    ("__builtin_choose_expr(1, 0, CALL)", False),
    ("__builtin_choose_expr(0, 0, CALL)", True),
    ("sizeof(*(int (*)[CALL + 1])data)", True),
])
def test_only_evaluated_registrations_supply_a_provider(tmp_path, expression, active):
    from utils.checks.bindings import providers

    call = 'wasm_runtime_register_natives("env", table, 1)'
    facts = extract(tmp_path, REGISTRATION + "void reg(void) { int data[2]; (void)("
                    + expression.replace("CALL", call) + "); }")
    rows, findings = providers([facts])
    assert not findings
    assert [r["field"] for r in rows] == (["api"] if active else [])


@pytest.mark.parametrize("operation", [
    'table[0].signature = "(I)i"',
    'table[0].symbol++',
    "signature[0] = '!'",
    "signature[0]++",
    "change(signature)",
    "n++",
    "n = 0",
])
@pytest.mark.parametrize("expression,active", [
    ("sizeof(OP)", False),
    ("_Generic(1, int: 0, default: (OP))", False),
    ("__builtin_choose_expr(0, (OP), 0)", False),
    ("__builtin_constant_p(OP)", False),
    ("_Generic(1, int: (OP), default: 0)", True),
    ("__builtin_choose_expr(1, (OP), 0)", True),
])
def test_only_evaluated_mutations_affect_registrations(tmp_path, operation, expression, active):
    from utils.checks.bindings import providers

    facts = extract(tmp_path, PRELUDE + """
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
extern int change(char *);
static char signature[] = "(*~)i";
static NativeSymbol table[] = {{"api", wrapper, signature, 0}};
void reg(void) {
    unsigned n = 1;
    (void)(EXPRESSION);
    wasm_runtime_register_natives("env", table, n);
}
""".replace("EXPRESSION", expression.replace("OP", operation)))
    rows, issues = providers([facts])
    if active:
        assert issues or not rows or rows[0]["signature_state"] == "unresolved"
    else:
        assert not issues
        assert [row["signature"] for row in rows] == ["(*~)i"]
