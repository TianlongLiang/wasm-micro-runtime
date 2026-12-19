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


@pytest.mark.parametrize(
    "action",
    [
        "NativeSymbol *entry = &p[0]; entry->func_ptr = 0;",
        "NativeSymbol *entry = p + 0; entry->symbol = 0;",
        "void *opaque = p; ((NativeSymbol *)opaque)->signature = 0;",
        "struct Holder h = {p}; h.ptr->attachment = 0;",
        "struct Holder h; h.ptr = p;",
        "saved = p;",
        "NativeSymbol **alias = &p; *alias = 0;",
        "void **slot = &p[0].func_ptr; *slot = 0;",
        "NativeSymbol *alias = p; alias->func_ptr = 0;",
        "p[0].func_ptr = 0;",
    ],
)
@pytest.mark.parametrize("initializer", ["NativeSymbol *p = table;", "NativeSymbol *p; get(&p);"])
def test_symbol_storage_cannot_escape_through_another_type(tmp_path, action, initializer):
    source = REGISTRATION + """
struct Holder { NativeSymbol *ptr; };
static NativeSymbol *saved;
unsigned get(NativeSymbol **out) { *out = table; return 1; }
void start(void) {
    INIT
    ACTION
    wasm_runtime_register_natives("port", p, 1);
}
"""
    rows, errors = providers(
        [extract(tmp_path, source.replace("INIT", initializer).replace("ACTION", action))]
    )
    assert errors and not rows


@pytest.mark.parametrize(
    "action,valid",
    [
        ("const char *name = p[0].symbol; log_name(name);", True),
        ("log_name(p->symbol);", True),
        ("NativeSymbol *alias = p; if (alias) log_name(alias->symbol);", True),
        ("NativeSymbol *entry = p; entry[0].symbol = 0;", False),
    ],
)
def test_symbol_reads_are_distinct_from_writes(tmp_path, action, valid):
    source = REGISTRATION + """
extern void log_name(const char *);
void start(void) {
    NativeSymbol *p = table;
    ACTION
    wasm_runtime_register_natives("port", p, 1);
}
"""
    rows, errors = providers([extract(tmp_path, source.replace("ACTION", action))])
    assert bool(rows) == valid and bool(errors) != valid


@pytest.mark.parametrize(
    "scope,action,later",
    [
        ("local", "change(&args.n_native_symbols);", ""),
        ("local", "RuntimeInitArgs *a = &args; change(&a->native_symbols);", ""),
        ("local", "unsigned *p = &args.n_native_symbols; *p = 0;", ""),
        ("local", "saved = &args;", ""),
        ("static", "", "void update(void) { args.n_native_symbols = 0; }"),
    ],
)
def test_full_init_requires_intact_arguments_at_the_call(tmp_path, scope, action, later):
    args = 'RuntimeInitArgs args = {"port", table, 1};'
    source = REGISTRATION + """
typedef struct {
    const char *native_module_name;
    NativeSymbol *native_symbols;
    unsigned n_native_symbols;
} RuntimeInitArgs;
extern void change(void *);
extern int wasm_runtime_full_init(RuntimeInitArgs *);
static RuntimeInitArgs *saved;
GLOBAL
void start(void) { LOCAL ACTION wasm_runtime_full_init(&args); }
"""
    source = source.replace("GLOBAL", "" if scope == "local" else "static " + args)
    source = source.replace("LOCAL", args if scope == "local" else "")
    rows, errors = providers([extract(tmp_path, source.replace("ACTION", action) + later)])
    assert not rows and errors


@pytest.mark.parametrize(
    "action,valid",
    [
        ("__builtin_memcpy(&args.options, &options, sizeof(options));", True),
        ("__builtin_memcpy(&args.n_native_symbols, &options, sizeof(options));", False),
        ("--args.n_native_symbols;", False),
    ],
)
def test_initializer_storage_distinguishes_unrelated_fields(tmp_path, action, valid):
    source = REGISTRATION + """
typedef struct RuntimeInitArgs {
    const char *native_module_name;
    NativeSymbol *native_symbols;
    unsigned n_native_symbols;
    unsigned options;
} RuntimeInitArgs;
extern int wasm_runtime_full_init(RuntimeInitArgs *);
void start(unsigned options) {
    RuntimeInitArgs args = {"port", table, 1};
    ACTION
    wasm_runtime_full_init(&args);
}
"""
    rows, errors = providers([extract(tmp_path, source.replace("ACTION", action))])
    assert bool(rows) == valid and bool(errors) != valid


@pytest.mark.parametrize("operator", ["=", "-=", "+=", "*=", "&=", "|=", "^=", "<<="])
def test_only_plain_assignment_defines_a_registration_count(tmp_path, operator):
    source = REGISTRATION + """
void start(void) {
    unsigned n = sizeof(table) / sizeof(*table);
    n OP 1;
    wasm_runtime_register_natives("port", table, n);
}
"""
    rows, errors = providers([extract(tmp_path, source.replace("OP", operator))])
    assert bool(rows) == (operator == "=")
    assert bool(errors) != bool(rows)


@pytest.mark.parametrize(
    "second,valid",
    [
        ("", True),
        ("current(&p, &n);", True),
        ("if (enabled) current(&p, &n);", False),
        ("enabled && (current(&p, &n), 1);", False),
        ("enabled ? current(&p, &n) : (void)0;", False),
        ("if (enabled) { NativeSymbol *q; current(&q, &n); }", False),
        ("if (enabled) { unsigned k; current(&p, &k); }", False),
    ],
)
def test_both_getter_outputs_must_reach_registration(tmp_path, second, valid):
    source = REGISTRATION + """
static NativeSymbol other[] = {{"state", wrapper, "(*~)i", 0}};
static void first(NativeSymbol **p, unsigned *n) { *p = table; *n = 1; }
static void current(NativeSymbol **p, unsigned *n) { *p = other; *n = 1; }
void start(int enabled) {
    NativeSymbol *p;
    unsigned n;
    first(&p, &n);
    SECOND
    wasm_runtime_register_natives("port", p, n);
}
"""
    rows, errors = providers([extract(tmp_path, source.replace("SECOND", second))])
    assert bool(rows) == valid and bool(errors) != valid
    if rows:
        assert rows[0]["field"] == ("state" if second else "api")


@pytest.mark.parametrize(
    "setup",
    [
        "unsigned count=0, n=count; count=1; NativeSymbol *p=table;",
        "unsigned count=0, copy=count, n=copy; count=1; NativeSymbol *p=table;",
        "unsigned n=1; NativeSymbol *q=other, *p=q; q=table;",
    ],
)
def test_reassigning_an_alias_source_does_not_change_a_saved_operand(tmp_path, setup):
    source = REGISTRATION + """
static NativeSymbol other[] = {{"state", wrapper, "(*~)i", 0}};
void start(void) { SETUP wasm_runtime_register_natives("port", p, n); }
"""
    rows, errors = providers([extract(tmp_path, source.replace("SETUP", setup))])
    assert not rows and errors


@pytest.mark.parametrize(
    "declaration,setup,args,valid",
    [
        ("static unsigned n = 1;", "", "table,n", False),
        ("static const unsigned n = 1;", "", "table,n", True),
        ("extern unsigned n; void set(void) { n = 1; }", "", "table,n", False),
        ("static NativeSymbol *p;", "p=table;", "p,1", False),
        ("", "static unsigned n = 1;", "table,n", False),
        ("static unsigned n = 1;", "unsigned k=n;", "table,k", False),
        ("", "NativeSymbol *p=table; unsigned n=1;", "p,n", True),
    ],
)
def test_only_constants_named_tables_and_automatic_operands(
    tmp_path, declaration, setup, args, valid
):
    source = REGISTRATION + declaration + f"""
void start(void) {{ {setup} wasm_runtime_register_natives("port", {args}); }}
"""
    rows, errors = providers([extract(tmp_path, source)])
    assert bool(rows) == valid and bool(errors) != valid


@pytest.mark.parametrize(
    "early",
    [
        "if (enabled) return 1;",
        "if (!enabled) return 0;",
        "if (enabled) goto skip;",
        "if (ready()) return 0;",
    ],
)
def test_earlier_transfers_make_override_order_uncertain(tmp_path, early):
    source = REGISTRATION + """
extern int ready(void);
int start(int enabled) {
    if (!wasm_runtime_register_natives("port", table, 1)) return 0;
    EARLY
    wasm_runtime_register_natives("port", table, 1);
skip:
    return 1;
}
"""
    rows, errors = providers([extract(tmp_path, source.replace("EARLY", early))])
    assert len(rows) == 1
    assert [e["code"] for e in errors] == ["PROVIDER_DYNAMIC"]


@pytest.mark.parametrize("failure", ["return 0;", "goto fail;", "{ log_error(); return 0; }"])
def test_prior_registration_failure_exit_allows_next_call(tmp_path, failure):
    source = REGISTRATION + """
extern void log_error(void);
int start(void) {
    if (!wasm_runtime_register_natives("port", table, 1)) FAILURE
    return wasm_runtime_register_natives("status", table, 1);
fail:
    return 0;
}
"""
    rows, errors = providers([extract(tmp_path, source.replace("FAILURE", failure))])
    assert not errors and [r["module"] for r in rows] == ["port", "status"]


@pytest.mark.parametrize("result,valid", [("0", True), ("1", False)])
def test_shared_cleanup_jump_requires_a_failure_result(tmp_path, result, valid):
    source = REGISTRATION + """
extern void cleanup(void);
_Bool start(int enabled) {
    if (!wasm_runtime_register_natives("port", table, 1)) goto fail;
    if (!enabled) goto fail;
    return wasm_runtime_register_natives("status", table, 1);
fail:
    cleanup();
    return RESULT;
}
"""
    rows, errors = providers([extract(tmp_path, source.replace("RESULT", result))])
    assert len(rows) == (2 if valid else 1)
    assert bool(errors) != valid


@pytest.mark.parametrize(
    "statement,valid",
    [
        ("if (n) CALL;", True),
        ("if (n && !CALL) return 0;", True),
        ("return CALL ? 0 : -1;", True),
        ("return CALL && enabled;", True),
        ("return CALL || enabled;", True),
        ("do { if (!CALL) return 0; } while (0);", True),
        ("return enabled ? CALL : 0;", False),
        ("if (!n) CALL;", False),
        ("return enabled && CALL;", False),
        ("return enabled || CALL;", False),
        ("do { if (enabled) break; CALL; } while (0);", False),
        ("do { CALL; } while (enabled);", False),
    ],
)
def test_guards_require_execution_and_an_unchanged_count(tmp_path, statement, valid):
    body = statement.replace("CALL", 'wasm_runtime_register_natives("port", table, n)')
    source = REGISTRATION + f"int start(int enabled) {{ unsigned n=1; {body} return 1; }}"
    rows, errors = providers([extract(tmp_path, source)])
    assert bool(rows) == valid and bool(errors) != valid


@pytest.mark.parametrize(
    "before,failure,valid",
    [
        ("", "log_error(name);", True),
        ("log_error(name);", "log_error(name);", True),
        ("--count;", "log_error(name);", False),
        ("if (count) return 0;", "log_error(name);", False),
        ("", "p->symbol = 0;", False),
        ("", "nested();", False),
    ],
)
def test_forwarder_may_log_but_cannot_change_inputs_or_register_twice(
    tmp_path, before, failure, valid
):
    source = REGISTRATION + """
extern void log_error(const char *);
static void nested(void) { wasm_runtime_register_natives("other", table, 1); }
static int install(const char *name, NativeSymbol *p, unsigned count) {
    BEFORE
    if (!wasm_runtime_register_natives(name, p, count)) {
        FAILURE
        return 0;
    }
    return 1;
}
int start(void) { return install("port", table, 1); }
"""
    rows, errors = providers(
        [extract(tmp_path, source.replace("BEFORE", before).replace("FAILURE", failure))]
    )
    assert any(row["module"] == "port" for row in rows) == valid
    assert bool(errors) != valid


@pytest.mark.parametrize(
    "status,invoke,count,valid",
    [
        ("0", "if (GET != 0) return 0;", "n", True),
        ("0", "if (GET) return 0;", "n", True),
        ("7", "GET;", "n", True),
        ("1", "if (GET != 0) return 0;", "n", False),
        ("unknown()", "GET;", "n", False),
        ("0", "unsigned rc = GET;", "rc", False),
        ("0", "n = GET;", "n", False),
    ],
)
def test_status_is_distinct_from_a_getter_count(tmp_path, status, invoke, count, valid):
    source = REGISTRATION + """
extern int unknown(void);
static int get(NativeSymbol **out, unsigned *size) {
    *out = table;
    *size = sizeof(table) / sizeof(*table);
    return STATUS;
}
int start(void) {
    NativeSymbol *p;
    unsigned n;
    INVOKE
    return wasm_runtime_register_natives("port", p, COUNT);
}
"""
    source = source.replace("STATUS", status).replace(
        "INVOKE", invoke.replace("GET", "get(&p, &n)")
    )
    rows, errors = providers([extract(tmp_path, source.replace("COUNT", count))])
    assert bool(rows) == valid and bool(errors) != valid


@pytest.mark.parametrize(
    "assign,valid",
    [("p=other;", True), ("if (enabled) p=other;", False), ("p->symbol=0; p=other;", False)],
)
def test_reusing_the_pointer_slot_preserves_previous_registration(tmp_path, assign, valid):
    source = REGISTRATION + """
static NativeSymbol other[] = {{"state", wrapper, "(*~)i", 0}};
int start(int enabled) {
    NativeSymbol *p = table;
    if (!wasm_runtime_register_natives("port", p, 1)) return 0;
    ASSIGN
    return wasm_runtime_register_natives("status", p, 1);
}
"""
    rows, errors = providers([extract(tmp_path, source.replace("ASSIGN", assign))])
    assert bool(errors) != valid
    if valid:
        assert [r["table"] for r in rows] == ["table", "other"]


@pytest.mark.parametrize("local", [True, False])
@pytest.mark.parametrize(
    "action,valid",
    [
        ("slots[0].p[0].func_ptr = 0;", False),
        ("NativeSymbol *entry = slots[0].p; entry->func_ptr = 0;", False),
        ("const struct Slot *s = &slots[0]; s->p->signature = 0;", False),
        ("log_name(slots[0].p[0].symbol);", True),
    ],
)
def test_constant_descriptor_does_not_make_its_table_constant(tmp_path, local, action, valid):
    slots = "static const struct Slot slots[] = {{table}};"
    code = REGISTRATION + """
extern void log_name(const char *);
struct Slot { NativeSymbol *p; };
GLOBAL
void update(void) { LOCAL ACTION }
void start(void) { wasm_runtime_register_natives("port", table, 1); }
"""
    code = code.replace("GLOBAL", "" if local else slots).replace("LOCAL", slots if local else "")
    rows, errors = providers([extract(tmp_path, code.replace("ACTION", action))])
    assert bool(rows) == valid and bool(errors) != valid


@pytest.mark.parametrize(
    "store",
    [
        "NativeSymbol *p=table, *old=p; p=other; old->func_ptr=0;",
        "NativeSymbol *p=table; replace(&p);",
        "NativeSymbol *const slots[]={table}; slots[0]->func_ptr=0;",
        "static NativeSymbol *const slots[]={table}; slots[0]->signature=0;",
        "NativeSymbol *(*fp)(void)=get; fp()->func_ptr=0;",
        'RuntimeInitArgs args={"port",table,1}; args.native_symbols->func_ptr=0;',
        "RuntimeInitArgs args={0}; args.native_symbols=table; args.native_symbols[0].signature=0;",
    ],
)
def test_writes_through_saved_table_values_cannot_leave_verified_imports(tmp_path, store):
    code = REGISTRATION + """
typedef struct { const char *native_module_name; NativeSymbol *native_symbols;
                 unsigned n_native_symbols; } RuntimeInitArgs;
static NativeSymbol other[] = {{"other", wrapper, "(*~)i", 0}};
static void replace(NativeSymbol **p) { (*p)->func_ptr = 0; }
static NativeSymbol *get(void) { return table; }
void start(void) { STORE wasm_runtime_register_natives("port", table, 1); }
"""
    rows, errors = providers([extract(tmp_path, code.replace("STORE", store))])
    assert errors


@pytest.mark.parametrize("result,valid", [("0", True), ("1", False), ("enabled", False)])
def test_registration_failure_cannot_return_success_before_an_override(tmp_path, result, valid):
    code = REGISTRATION + """
_Bool start(int enabled) {
    if (!wasm_runtime_register_natives("port", table, 1)) return RESULT;
    return wasm_runtime_register_natives("port", table, 1);
}
"""
    rows, errors = providers([extract(tmp_path, code.replace("RESULT", result))])
    assert bool(errors) != valid and len(rows) == (2 if valid else 1)


@pytest.mark.parametrize("assignment", [False, True])
@pytest.mark.parametrize("change", ["p = other;", "n = 0;"])
def test_runtime_initializer_field_does_not_follow_a_later_rebinding(tmp_path, assignment, change):
    init = (
        "RuntimeInitArgs args = {0}; args.native_symbols=p; args.n_native_symbols=n; "
        'args.native_module_name="port";'
        if assignment
        else 'RuntimeInitArgs args={"port",p,n};'
    )
    source = REGISTRATION + """
typedef struct { const char *native_module_name; NativeSymbol *native_symbols;
                 unsigned n_native_symbols; } RuntimeInitArgs;
static NativeSymbol other[] = {{"other", wrapper, "(*~)i", 0}};
extern int wasm_runtime_full_init(RuntimeInitArgs *);
void start(void) {
    NativeSymbol *p = table;
    unsigned n = 1;
    INIT
    CHANGE
    wasm_runtime_full_init(&args);
}
"""
    rows, errors = providers(
        [extract(tmp_path, source.replace("INIT", init).replace("CHANGE", change))]
    )
    assert errors or [row["table"] for row in rows] == ["table"]


@pytest.mark.parametrize(
    "body",
    [
        "*p=table; return 1;",
        "*p=table; enabled && (*n=1); return 0;",
        "enabled ? (*p=table) : 0; *n=1; return 0;",
    ],
)
def test_unwritten_getter_outputs_are_not_definitions(tmp_path, body):
    source = REGISTRATION + """
extern int enabled;
static int get(NativeSymbol **p, unsigned *n) { BODY }
void start(void) {
    NativeSymbol *p;
    unsigned n = 0;
    get(&p,&n);
    wasm_runtime_register_natives("port", p, n);
}
"""
    rows, errors = providers([extract(tmp_path, source.replace("BODY", body))])
    assert errors and not rows


@pytest.mark.parametrize(
    "error_path,valid",
    [
        ("cleanup(); return 0;", True),
        ("return 0;", True),
        ("cleanup(); return 1;", False),
        ("if (ready()) return 1; return 0;", False),
        ("goto done;", False),
    ],
)
def test_initialization_and_first_registration_may_share_only_a_failure_exit(
    tmp_path, error_path, valid
):
    source = REGISTRATION + """
extern void cleanup(void);
extern _Bool ready(void);
_Bool start(void) {
    if (!ready()) goto fail;
    unsigned n = sizeof(table) / sizeof(*table);
    if (n > 0 && !wasm_runtime_register_natives("port", table, n))
        goto fail;
done:
    return 1;
fail:
    ERROR_PATH
}
"""
    rows, errors = providers([extract(tmp_path, source.replace("ERROR_PATH", error_path))])
    assert bool(rows) == valid and bool(errors) != valid


@pytest.mark.parametrize(
    "code,valid",
    [
        ("do { if (level) break; } while (0); CALL;", True),
        ("for (int i=0;i<1;i++) if (level) continue; CALL;", True),
        ("switch (level) {case 2: break; default: break;} CALL;", True),
        ("do { switch (level) {case 2: break;} CALL; } while (0);", True),
        ("do { switch (level) {case 2: continue;} CALL; } while (0);", False),
        ("do { if (level) break; CALL; } while (0);", False),
        ("do { if (level) continue; CALL; } while (0);", False),
        ("TRACE(level); CALL;", True),
    ],
)
def test_transfer_target_must_end_before_registration(tmp_path, code, valid):
    call = 'wasm_runtime_register_natives("port",table,1)'
    source = REGISTRATION + """
extern void log_message(const char *, ...);
#define TRACE(level) do { if (!(level)) break; if ((level)<2) break; \\
    log_message("level %d", level); if ((level)==2) break; if (level) break; } while (0)
void start(int level) { CODE }
"""
    rows, errors = providers(
        [extract(tmp_path, source.replace("CODE", code.replace("CALL", call)))]
    )
    assert bool(rows) == valid and bool(errors) != valid


@pytest.mark.parametrize(
    "result,exit_path,tail,valid",
    [
        ("_Bool", "if (!start_board()) return 0;", "", True),
        ("_Bool", "if (!start_board()) return 1;", "", False),
        ("int", "if (rc) return -7;", "", True),
        ("int", "if (!start_board()) return 0;", "", False),
        ("int", "if (rc != 0) return rc;", "", True),
        ("int", "if (0 != rc) { return rc; }", "", True),
        ("int", "if (rc == 0) return rc;", "", False),
        ("int", "if (rc) { rc=0; return rc; }", "", False),
        ("int", "if (rc) return (unsigned char)rc;", "", False),
        ("int", "if (rc) goto bad;", "bad: return rc;", True),
        ("int", "if (rc) goto bad;", "bad: finish(); return -5;", True),
        ("int", "if (rc) goto bad;", "bad: return 0;", False),
        ("_Bool", "if (!start_board()) goto bad;", "bad: finish(); return 0;", True),
        ("_Bool", "if (!start_board()) goto bad;", "bad: finish(); return 1;", False),
        ("_Bool", "if (!start_board()) goto bad;", "bad: return rc;", False),
    ],
)
def test_setup_failures_cannot_masquerade_as_success(tmp_path, result, exit_path, tail, valid):
    source = REGISTRATION + f"""
extern int check_board(void);
extern _Bool start_board(void);
extern void finish(void);
{result} start(void) {{
    int rc = check_board();
    {exit_path}
    wasm_runtime_register_natives("port",table,1);
    return 1;
    {tail}
}}
"""
    rows, errors = providers([extract(tmp_path, source)])
    assert bool(rows) == valid and bool(errors) != valid
