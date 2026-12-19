"""Validate provider and ABI decisions with compiled registration examples."""

import pytest

from utils.checks.bindings import providers
from utils.checks.signatures import check_wrapper

from ..ast_helpers import PRELUDE, REGISTRATION, extract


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
    facts = extract(
        tmp_path,
        REGISTRATION
        + """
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
""".replace("COUNT", value),
    )
    rows, errors = providers([facts])
    assert bool(rows) == valid
    assert bool(errors) != valid


@pytest.mark.parametrize(
    "attribute,option,expected",
    [
        ("", "-mregparm=0", "c"),
        ("__attribute__((regparm(3)))", "-mregparm=0", "unsupported"),
        ("", "-mregparm=3", "unsupported"),
        ("__attribute__((regparm(0)))", "-mregparm=3", "c"),
    ],
)
def test_x86_register_parameter_abi_is_not_the_default_c_trampoline(
    tmp_path, attribute, option, expected
):
    source = (
        REGISTRATION.replace("static int wrapper", f"static int {attribute} wrapper")
        + """
    void start(void) { wasm_runtime_register_natives("env", table, 1); }
    """
    )
    facts = extract(tmp_path, source, flags=("-m32", option))
    rows, errors = providers([facts])
    assert not errors and len(rows) == 1
    assert rows[0]["function"]["calling_convention"] == expected
    assert [f["code"] for f in check_wrapper(rows[0])] == (
        ["WRAPPER_ABI"] if expected == "unsupported" else []
    )


def test_bit_precise_integer_storage_is_not_an_ordinary_abi_slot(tmp_path):
    facts = extract(
        tmp_path,
        """
typedef void *wasm_exec_env_t;
typedef unsigned _BitInt(17) Small;
Small wrap(wasm_exec_env_t env, Small n) { return n; }
""",
    )
    function = next(f for f in facts["functions"] if f["name"] == "wrap")
    assert function["params"][1]["size"] == 4
    issues = check_wrapper({"signature": "(i)i", "function": function})
    assert [(f["path"], f["status"]) for f in issues] == [
        ("param[0]", "unverified"),
        ("result", "unverified"),
    ]


@pytest.mark.parametrize(
    "body",
    [
        "if (enabled) { int ok = CALL; (void)ok; }",
        "while (enabled--) { int ok = CALL; (void)ok; }",
        "switch (enabled) { case 1: { int ok = CALL; (void)ok; } }",
        "if (!n != 0) CALL;",
        "if (-n > 0) CALL;",
        "if ((unsigned char)n != 0) CALL;",
        'if (n != 0) wasm_runtime_register_natives("env", table, !n);',
    ],
)
def test_registration_guard_needs_the_unchanged_count(tmp_path, body):
    call = 'wasm_runtime_register_natives("env", table, n)'
    facts = extract(
        tmp_path,
        REGISTRATION + "void reg(int enabled) { int n = 1;" + body.replace("CALL", call) + "}",
    )
    rows, issues = providers([facts])
    assert not rows
    assert [f["code"] for f in issues] == ["PROVIDER_DYNAMIC"]


@pytest.mark.parametrize("guard", ["", "if (n > 0)", "if ((unsigned long)n != 0)"])
def test_registration_initializer_keeps_valid_guards(tmp_path, guard):
    facts = extract(
        tmp_path,
        REGISTRATION
        + f"""
void reg(void) {{
    unsigned n = 1;
    {guard} {{ int ok = wasm_runtime_register_natives("env", table, n); (void)ok; }}
}}
""",
    )
    rows, issues = providers([facts])
    assert not issues and [r["field"] for r in rows] == ["api"]
    assert facts["registration_calls"][0]["count_guard"] == bool(guard)


@pytest.mark.parametrize(
    "expression,active",
    [
        ("sizeof(CALL)", False),
        ("__builtin_constant_p(CALL)", False),
        ("_Generic(CALL, int: 1, default: 0)", False),
        ("_Generic(1, int: 0, default: CALL)", False),
        ("_Generic(1, int: CALL, default: 0)", True),
        ("__builtin_choose_expr(1, 0, CALL)", False),
        ("__builtin_choose_expr(0, 0, CALL)", True),
        ("sizeof(*(int (*)[CALL + 1])data)", True),
    ],
)
def test_only_evaluated_registrations_supply_a_provider(tmp_path, expression, active):
    call = 'wasm_runtime_register_natives("env", table, 1)'
    facts = extract(
        tmp_path,
        REGISTRATION
        + "void reg(void) { int data[2]; (void)("
        + expression.replace("CALL", call)
        + "); }",
    )
    rows, findings = providers([facts])
    assert not findings
    assert [r["field"] for r in rows] == (["api"] if active else [])


@pytest.mark.parametrize(
    "operation",
    [
        'table[0].signature = "(I)i"',
        "table[0].symbol++",
        "signature[0] = '!'",
        "signature[0]++",
        "change(signature)",
        "n++",
        "n = 0",
    ],
)
@pytest.mark.parametrize(
    "expression,active",
    [
        ("sizeof(OP)", False),
        ("_Generic(1, int: 0, default: (OP))", False),
        ("__builtin_choose_expr(0, (OP), 0)", False),
        ("__builtin_constant_p(OP)", False),
        ("_Generic(1, int: (OP), default: 0)", True),
        ("__builtin_choose_expr(1, (OP), 0)", True),
    ],
)
def test_only_evaluated_mutations_affect_registrations(tmp_path, operation, expression, active):
    facts = extract(
        tmp_path,
        PRELUDE
        + """
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
extern int change(char *);
static char signature[] = "(*~)i";
static NativeSymbol table[] = {{"api", wrapper, signature, 0}};
void reg(void) {
    unsigned n = 1;
    (void)(EXPRESSION);
    wasm_runtime_register_natives("env", table, n);
}
""".replace("EXPRESSION", expression.replace("OP", operation)),
    )
    rows, issues = providers([facts])
    if active:
        assert issues or not rows or rows[0]["signature_state"] == "unresolved"
    else:
        assert not issues
        assert [row["signature"] for row in rows] == ["(*~)i"]
