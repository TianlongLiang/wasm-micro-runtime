"""Resolve only registrations and definitions visible in the C build."""

import pytest

from utils.checks.bindings import providers, resolve

from ..ast_helpers import NATIVE_SYMBOLS, extract


def call(**changes):
    return dict(
        {
            "caller": "init",
            "function": "wasm_runtime_register_natives",
            "module": "env",
            "table": "api",
            "count": 1,
            "mode": "normal",
            "conditional": False,
            "unresolved": False,
            "getter": None,
            "count_getter": changes.get("getter"),
            "location": "api.c:1",
        },
        **changes,
    )


def table(name="api", *fields):
    return {
        "name": name,
        "internal": False,
        "rows": [{"name": f, "function": "impl", "signature": "(i)i"} for f in fields or ("foo",)],
    }


def unit(*calls, source="api.c"):
    return {
        "source": source,
        "target": "x86_64-pc-linux-gnu",
        "tables": [table()],
        "functions": [{"name": "impl", "defined": True}],
        "registration_calls": calls,
        "getters": [],
        "dynamic_tables": [],
        "feature_macros": {},
    }


def test_exact_name_then_underscore_alias_in_newest_table_first():
    u = unit(call(), call(table="later"))
    u["tables"] = [table("api", "_foo"), table("later", "foo", "_foo")]
    imp = {"module": "env", "field": "_foo"}
    rows, errors = providers([u])
    assert not errors and len(rows) == 2
    assert resolve(imp, rows)["table"] == "later"
    assert resolve(dict(imp, module="other"), rows) is None
    u["registration_calls"][1]["count"] = 2
    assert resolve(imp, providers([u])[0])["field"] == "_foo"


def test_cross_file_getter_and_wrapper_definitions_respect_internal_linkage():
    caller = unit(
        *(
            call(module=m, getter="get_api", table=None, count=None)
            for m in ("wasi_unstable", "wasi_snapshot_preview1")
        ),
        source="init.c",
    )
    caller["tables"] = []
    api = unit()
    api["getters"] = [{"function": "get_api", "table": "api", "count": 1, "unresolved": False}]
    api["functions"][0]["defined"] = False
    rows, errors = providers([api, caller])
    assert not errors and len(rows) == 2
    assert all(r["unit"] is caller for r in rows)
    caller["functions"][0]["internal"] = True
    assert providers([api, caller])[0][0]["function"] is None
    api["getters"][0]["internal"] = True
    assert providers([api, caller])[1][0]["code"] == "GETTER_UNRESOLVED"


def test_incomplete_registration_and_mutable_table():
    for registration in (
        call(table="missing"),
        call(count=2),
        call(module=None),
        call(conditional=True, count_guard=False),
        call(unresolved=True),
    ):
        assert providers([unit(registration)])[1]
    u = unit(call(conditional=True, count_guard=True))
    assert not providers([u])[1]
    other = unit(source="other.c")
    other.update(tables=[], dynamic_tables=["api"])
    assert providers([u, other])[1][0]["code"] == "TABLE_DYNAMIC"
    u["tables"][0]["internal"] = True
    assert not providers([u, other])[1]
    u["tables"][0]["dynamic"] = True
    assert providers([u])[1][0]["code"] == "TABLE_DYNAMIC"


def test_ambiguous_order_and_duplicates():
    u = unit(call(), call(caller="other", table="later"))
    u["tables"].append(table("later", "bar"))
    assert not providers([u])[1]
    u["tables"][1] = table("later", "_foo")
    assert providers([u])[1][0]["code"] == "PROVIDER_ORDER"
    u["tables"][1] = table("later", "bar", "bar")
    u["registration_calls"][1]["count"] = 2
    assert providers([u])[1][0]["code"] == "DUPLICATE_PROVIDER"


def test_inconsistent_feature_macros():
    u = unit(call())
    u["feature_macros"] = {"WAMR_BUILD_REF_TYPES": 1}
    assert providers([u])[0][0]["features"]["reference_types"]
    for value in (0, None):
        u["feature_macros"]["WASM_ENABLE_REF_TYPES"] = value
        assert providers([u])[1][0]["code"] == "FEATURE_CONFIG"


def test_registration_forwarder_resolved_at_calls_across_units(tmp_path):
    common = (
        NATIVE_SYMBOLS
        + """
    extern int demo_register(const char *, NativeSymbol *, unsigned);
    """
    )
    definition = extract(
        tmp_path,
        common
        + """
    int demo_register(const char *name, NativeSymbol *api, unsigned count) {
        return wasm_runtime_register_natives(name, api, count);
    }""",
    )
    other = tmp_path / "other"
    other.mkdir()
    calls = extract(
        other,
        common
        + """
    static int impl(void *env) { return 0; }
    static NativeSymbol api[] = {{"read", impl, "()i", 0}};
    void start(void) { demo_register("sensor", api, 1); }""",
    )
    rows, errors = providers([definition, calls])
    assert not errors, errors
    assert [(r["module"], r["field"]) for r in rows] == [("sensor", "read")]


def test_changed_or_unrelated_helpers_are_not_registration_forwarders(tmp_path):
    common = (
        NATIVE_SYMBOLS
        + """
    static int impl(void *env) { return 0; }
    static NativeSymbol api[] = {{"read", impl, "()i", 0}};
    int demo_register(const char *name, NativeSymbol *p, unsigned n) { BODY }
    void start(void) { demo_register("sensor", api, 1); }
    """
    )
    for body in (
        "n--; return wasm_runtime_register_natives(name, p, n);",
        "return wasm_runtime_register_natives(name, p, (unsigned char)n);",
        "return n && wasm_runtime_register_natives(name, p, n);",
    ):
        rows, errors = providers([extract(tmp_path, common.replace("BODY", body))])
        assert errors and not rows
    rows, _ = providers([extract(tmp_path, common.replace("BODY", "return n > 0;"))])
    assert not rows


GETTER_CALL = (
    NATIVE_SYMBOLS
    + """
static int impl(void *env) { return 0; }
static NativeSymbol api[] = {{"read", impl, "()i", 0}};
unsigned get_api(NativeSymbol **out) { *out = api; return 1; }
NativeSymbol *pointer(void) { return api; }
int helper(const char *name, NativeSymbol *p, unsigned n) { p->symbol = name; return n; }
void start(void (*change)(NativeSymbol *)) {
    NativeSymbol *p;
    unsigned count = get_api(&p);
    NativeSymbol *alias = p;
    ACTION
    wasm_runtime_register_natives("sensor", p, count);
}
"""
)


def test_modified_or_escaped_getter_tables_are_dynamic(tmp_path):
    for action in (
        "p[0].func_ptr = 0;",
        "alias->signature = 0;",
        "pointer()->attachment++;",
        'helper("other", p, count);',
        "change(alias);",
        "change(api);",
    ):
        rows, errors = providers([extract(tmp_path, GETTER_CALL.replace("ACTION", action))])
        assert not rows and "TABLE_DYNAMIC" in {e["code"] for e in errors}, action


def test_getter_escape_resolves_in_defining_unit(tmp_path):
    start = GETTER_CALL.index("void start")
    owner = extract(tmp_path, GETTER_CALL[:start])
    other = tmp_path / "other"
    other.mkdir()
    declaration = (
        GETTER_CALL[: GETTER_CALL.index("static int")] + "unsigned get_api(NativeSymbol **);"
    )
    for action in ("", "change(p);"):
        caller = extract(other, declaration + GETTER_CALL[start:].replace("ACTION", action))
        rows, errors = providers([owner, caller])
        assert bool(errors) == bool(action)
        assert len(rows) == (0 if action else 1)


def test_function_pointer_registration_does_not_establish_a_provider(tmp_path):
    text = GETTER_CALL.replace(
        "ACTION",
        """
        int (*reg)(const char *, NativeSymbol *, unsigned) = wasm_runtime_register_natives;
    """,
    ).replace('wasm_runtime_register_natives("sensor"', 'reg("sensor"')
    rows, errors = providers([extract(tmp_path, text)])
    assert not rows and "PROVIDER_UNRESOLVED" in {e["code"] for e in errors}


def test_external_helper_receiving_getter_result_is_unresolved(tmp_path):
    source = GETTER_CALL.replace("ACTION", "").replace(
        'wasm_runtime_register_natives("sensor"', 'sdk_register("sensor"'
    )
    for table in ("p", "pointer()", "api"):
        text = source.replace('"sensor", p, count', f'"sensor", {table}, count')
        text = text.replace(
            "void start",
            "extern int sdk_register(const char *, NativeSymbol *, unsigned);\nvoid start",
        )
        rows, errors = providers([extract(tmp_path, text)])
        assert not rows
        assert [e["code"] for e in errors] == ["PROVIDER_UNRESOLVED"]


def test_forwarder_chain_qualifiers_and_void_discard(tmp_path):
    common = (
        NATIVE_SYMBOLS
        + """
    static int impl(void *env) { return 0; }
    static NativeSymbol api[] = {{"read", impl, "()i", 0}};
    int inner(const char *n, NativeSymbol *p, unsigned c) {
        return wasm_runtime_register_natives(n,p,c);
    }
    void outer(char *n, NativeSymbol *p, unsigned c) {
        (void)inner(n,p,c);
    }
    void start(void) { outer("port", api, 1); }
    """
    )
    rows, errors = providers([extract(tmp_path, common)])
    assert not errors, errors
    assert [(r["module"], r["field"]) for r in rows] == [("port", "read")]


def test_cyclic_forwarders_do_not_prove_registration(tmp_path):
    text = """
    typedef struct NativeSymbol { const char *symbol; void *func_ptr;
        const char *signature; void *attachment; } NativeSymbol;
    static int impl(void *env) { return 0; }
    static NativeSymbol api[] = {{"read", impl, "()i", 0}};
    int outer(const char *, NativeSymbol *, unsigned);
    int inner(const char *n, NativeSymbol *p, unsigned c) { return outer(n,p,c); }
    int outer(const char *n, NativeSymbol *p, unsigned c) { return inner(n,p,c); }
    void start(void) { outer("port",api,1); }
    """
    rows, errors = providers([extract(tmp_path, text)])
    assert not rows and [e["code"] for e in errors] == ["PROVIDER_UNRESOLVED"]


def test_forwarder_chain_keeps_changed_argument_unverified(tmp_path):
    text = (
        NATIVE_SYMBOLS
        + """
    static int impl(void *env) { return 0; }
    static NativeSymbol api[] = {{"read", impl, "()i", 0}};
    int inner(const char *n, NativeSymbol *p, unsigned c) {
        return wasm_runtime_register_natives(n,p,c);
    }
    void outer(char *n, NativeSymbol *p, unsigned c) { (void)inner(n,p,c+1); }
    void start(void) { outer("port",api,1); }
    """
    )
    rows, errors = providers([extract(tmp_path, text)])
    assert not rows and errors


def test_forwarding_chain_requires_the_terminal_definition(tmp_path):
    prefix = GETTER_CALL.split("void start")[0]
    caller = extract(
        tmp_path,
        prefix
        + """
        extern int inner(const char *, NativeSymbol *, unsigned);
        int outer(char *name, NativeSymbol *p, unsigned n) { return inner(name,p,n); }
        void start(void) { outer("port", api, 1); }
    """,
    )
    rows, errors = providers([caller])
    assert not rows and errors[0]["code"] == "PROVIDER_UNRESOLVED"
    other = tmp_path / "other"
    other.mkdir()
    target = extract(
        other,
        prefix.split("static int impl")[0]
        + """
        int inner(const char *name, NativeSymbol *p, unsigned n) {
            return wasm_runtime_register_natives(name,p,n);
        }
    """,
    )
    rows, errors = providers([caller, target])
    assert not errors and len(rows) == 1


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("(_Bool)2", ["first"]),
        ("(unsigned char)256", []),
        ("(_Bool)n", ["first"]),
        ("n", ["first", "second"]),
    ],
)
def test_registration_count_conversions_keep_their_value(tmp_path, expression, expected):
    text = (
        NATIVE_SYMBOLS
        + """
    static int impl(void *env) { return 0; }
    static NativeSymbol api[] = {{"first",impl,"()i",0},{"second",impl,"()i",0}};
    void start(void) { unsigned n=2; wasm_runtime_register_natives("env",api,EXPR); }
    """
    )
    rows, errors = providers([extract(tmp_path, text.replace("EXPR", expression))])
    assert not errors, errors
    assert [r["field"] for r in rows] == expected


@pytest.mark.parametrize("argument", ["n-1", "(_Bool)n", "(unsigned char)n", "other"])
def test_getter_count_fallback_requires_the_same_unchanged_count(tmp_path, argument):
    text = (
        NATIVE_SYMBOLS
        + """
    extern unsigned unrelated(void);
    static int impl(void *env) { return 0; }
    static NativeSymbol api[]={{"first",impl,"()i",0},{"second",impl,"()i",0}};
    unsigned getter(NativeSymbol **out) { *out=api;return 2; }
    void start(void) { NativeSymbol *p;unsigned n=getter(&p);unsigned other=unrelated();
        wasm_runtime_register_natives("env",p,ARG); }
    """
    )
    rows, errors = providers([extract(tmp_path, text.replace("ARG", argument))])
    assert errors and not rows


def test_pointer_return_getter_overwrites_initialized_count(tmp_path):
    text = (
        NATIVE_SYMBOLS
        + """
    static int impl(void *env) { return 0; }
    static NativeSymbol api[]={{"first",impl,"()i",0},{"second",impl,"()i",0}};
    NativeSymbol *getter(unsigned *count) { *count=1;return api; }
    void start(void) { unsigned n=2;NativeSymbol *p=getter(&n);
        wasm_runtime_register_natives("env",p,n); }
    """
    )
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors, errors
    assert [row["field"] for row in rows] == ["first"]


def test_zero_initialized_full_init_has_implicit_zero_count(tmp_path):
    text = (
        GETTER_CALL.split("void start")[0]
        + """
    typedef struct {
        const char *native_module_name;
        NativeSymbol *native_symbols;
        unsigned n_native_symbols;
    } RuntimeInitArgs;
    extern int wasm_runtime_full_init(RuntimeInitArgs *);
    void start(void) { RuntimeInitArgs args = {0}; wasm_runtime_full_init(&args); }
    """
    )
    assert providers([extract(tmp_path, text)]) == ([], [])


@pytest.mark.parametrize(
    "body",
    [
        "*out=api; replace(out); return 1;",
        "*out=api; return 1; *out=other; return 1;",
        "*out=api; *out=0; return 1;",
        "*out=api; *out=other; return 1;",
        "*out=api; ++*out; return 1;",
        "*out=api; NativeSymbol **alias=out; replace(alias); return 1;",
    ],
)
def test_getter_output_rewrites_cannot_leave_static_providers(tmp_path, body):
    text = (
        NATIVE_SYMBOLS
        + """
    extern void replace(NativeSymbol **);
    static int impl(void *env) { return 0; }
    static NativeSymbol api[]={{"first",impl,"()i",0}}, other[]={{"second",impl,"()i",0}};
    unsigned getter(NativeSymbol **out) { BODY }
    void start(void) { NativeSymbol *p;unsigned n=getter(&p);
        wasm_runtime_register_natives("env",p,n); }
    """
    )
    rows, errors = providers([extract(tmp_path, text.replace("BODY", body))])
    assert errors and not rows


def test_volatile_table_cannot_be_proved_static(tmp_path):
    text = GETTER_CALL.replace("ACTION", "").replace(
        "static NativeSymbol api", "static volatile NativeSymbol api"
    )
    rows, errors = providers([extract(tmp_path, text)])
    assert not rows and any(e["code"] == "TABLE_DYNAMIC" for e in errors)


@pytest.mark.parametrize("reverse", [False, True])
def test_wamr_sort_can_change_a_shared_table_prefix(reverse):
    calls = [call(module="other", count=2), call(count=1)]
    u = unit(*(reversed(calls) if reverse else calls))
    u["tables"] = [table("api", "z", "a")]
    rows, issues = providers([u])
    assert [f["code"] for f in issues] == ["TABLE_DYNAMIC"]
    assert not resolve({"module": "env", "field": "z"}, rows)
    assert not resolve({"module": "env", "field": "a"}, rows)
    assert resolve({"module": "other", "field": "z"}, rows)
    # An already stable prefix is safe, even when it is shorter.
    u["tables"] = [table("api", "a", "z")]
    rows, issues = providers([u])
    assert not issues
    assert resolve({"module": "env", "field": "a"}, rows)


def test_shared_getter_and_direct_registration_refer_to_the_same_storage():
    u = unit(call(module="other", count=2), call(table=None, getter="get", count=1))
    u["tables"] = [table("api", "z", "a")]
    u["getters"] = [{"function": "get", "table": "api", "count": 2, "unresolved": False}]
    rows, issues = providers([u])
    assert [f["code"] for f in issues] == ["TABLE_DYNAMIC"]
    assert [r["module"] for r in rows] == ["other", "other"]


def test_ambiguous_precedence_never_selects_an_arbitrary_wrapper():
    u = unit(call(), call(caller="other", table="second"))
    u["tables"].append(table("second", "_foo"))
    for _ in range(2):
        rows, issues = providers([u])
        assert [f["code"] for f in issues] == ["PROVIDER_ORDER"]
        assert resolve({"module": "env", "field": "_foo"}, rows) is None
        assert resolve({"module": "env", "field": "foo"}, rows)["table"] == "api"
        u["registration_calls"] = u["registration_calls"][::-1]


STRING_HEADER = (
    NATIVE_SYMBOLS
    + """
typedef struct WASMExecEnv *wasm_exec_env_t;
static int impl(wasm_exec_env_t env, int x) { return x; }
"""
)


def string_registration(
    change="", qualifier="", module='"env"', symbol='"api"', signature='"(i)i"'
):
    return (
        STRING_HEADER
        + f"""
static {qualifier}char module_name[]="env", symbol_name[]="api", sig[]="(i)i";
static NativeSymbol symbols[]={{{{{symbol}, impl, {signature}, 0}}}};
void reg(void) {{ {change} wasm_runtime_register_natives({module}, symbols, 1); }}
"""
    )


@pytest.mark.parametrize(
    "change,kwargs",
    [
        ("sig[1]=73;", {"signature": "sig"}),
        ("symbol_name[0]=120;", {"symbol": "symbol_name"}),
        ("module_name[0]=120;", {"module": "module_name"}),
        ("char *p=sig; p[1]=73;", {"signature": "sig"}),
        ("char *p=0; p=sig; p[1]=73;", {"signature": "sig"}),
        ("struct Alias { char *p; } a={sig}; a.p[1]=73;", {"signature": "sig"}),
        ("struct Alias { char *p; } a={0}; a.p=sig; a.p[1]=73;", {"signature": "sig"}),
        ("extern void update(char *); update(sig);", {"signature": "sig"}),
        ("extern void update(const char *); update(sig);", {"signature": "sig"}),
    ],
)
def test_mutated_registration_string_is_incomplete(tmp_path, change, kwargs):
    rows, errors = providers([extract(tmp_path, string_registration(change, **kwargs))])
    if "signature" in kwargs:
        assert not errors and len(rows) == 1
        assert rows[0]["signature"] is None and rows[0]["signature_state"] == "unresolved"
    else:
        assert errors and not rows


@pytest.mark.parametrize("qualifier", ["", "const "])
def test_unchanged_arrays_are_known(tmp_path, qualifier):
    rows, errors = providers(
        [
            extract(
                tmp_path,
                string_registration(
                    qualifier=qualifier, module="module_name", symbol="symbol_name", signature="sig"
                ),
            )
        ]
    )
    assert not errors
    assert [(r["module"], r["field"], r["signature"]) for r in rows] == [("env", "api", "(i)i")]


def test_const_array_reader_preserves_literal(tmp_path):
    rows, errors = providers(
        [
            extract(
                tmp_path,
                string_registration(
                    "extern void read_string(const char *); read_string(sig);",
                    qualifier="const ",
                    signature="sig",
                ),
            )
        ]
    )
    assert not errors
    assert rows[0]["signature"] == "(i)i"


def test_reassigned_module_pointer_is_not_folded_to_initializer(tmp_path):
    text = string_registration("extern void update(const char **); update(&p);", module="p")
    text = text.replace("void reg(void)", 'static const char *p="env"; void reg(void)')
    rows, errors = providers([extract(tmp_path, text)])
    assert errors and not rows


def test_module_pointer_overwritten_through_an_alias(tmp_path):
    text = string_registration('const char **alias=&p; *alias="other";', module="p")
    text = text.replace("void reg(void)", 'static const char *p="env"; void reg(void)')
    rows, errors = providers([extract(tmp_path, text)])
    assert errors and not rows


def test_embedded_zero_uses_c_string_semantics(tmp_path):
    rows, errors = providers(
        [
            extract(
                tmp_path,
                string_registration(
                    module=r'"env\0ignored"', symbol=r'"api\0ignored"', signature=r'"(i)i\0ignored"'
                ),
            )
        ]
    )
    assert not errors
    assert [(r["module"], r["field"], r["signature"]) for r in rows] == [("env", "api", "(i)i")]


def test_changed_row_name_invalidates_table_before_fallback(tmp_path):
    text = string_registration("symbol_name[0]=120;", symbol="symbol_name")
    text = text.replace(
        'static NativeSymbol symbols[]={{symbol_name, impl, "(i)i", 0}};',
        'static NativeSymbol symbols[]={{symbol_name, impl, "(i)i", 0}, {"api", impl, "(i)i", 0}};',
    )
    text = text.replace("symbols, 1)", "symbols, 2)")
    rows, errors = providers([extract(tmp_path, text)])
    assert errors and not rows


@pytest.mark.parametrize(
    "declaration",
    ['static char sig[4]="(i)i";', 'static volatile char sig[]="(i)i";', 'char sig[]="(i)i";'],
)
def test_unterminated_volatile_or_externally_mutable_signature_is_unresolved(tmp_path, declaration):
    text = (
        STRING_HEADER
        + declaration
        + 'static NativeSymbol symbols[]={{"api", impl, (const char *)sig, 0}}; void reg(void) { wasm_runtime_register_natives("env", symbols, 1); }'
    )
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors
    assert rows[0]["signature_state"] == "unresolved"


def test_forwarded_registration_preserves_unchanged_arrays(tmp_path):
    text = string_registration(module="module_name", symbol="symbol_name", signature="sig")
    text = text.replace(
        "void reg(void)",
        "static int forward(const char *name, NativeSymbol *table, unsigned count) { return wasm_runtime_register_natives(name, table, count); } void reg(void)",
    )
    text = text.replace(
        "wasm_runtime_register_natives(module_name, symbols, 1)", "forward(module_name, symbols, 1)"
    )
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors
    assert [(r["module"], r["field"], r["signature"]) for r in rows] == [("env", "api", "(i)i")]


@pytest.mark.parametrize(
    "operation,safe",
    [
        ("return !strcmp(list[i].symbol, name);", True),
        ("return list->func_ptr != 0;", True),
        ("return list && list[i].symbol;", True),
        ("if (list) return list->signature != 0;", True),
        ("if (list) save(list);", False),
        ("((NativeSymbol *)list)->signature = 0;", False),
        ("save(list);", False),
        ("save(&list[i]);", False),
        ("save(&list[i].symbol);", False),
    ],
)
@pytest.mark.parametrize(
    "signature,arguments",
    [
        ("const char *name, const NativeSymbol *list, unsigned i", '"port", p, 0'),
        ("const NativeSymbol *list, const char *name, unsigned i", 'p, "port", 0'),
    ],
)
def test_const_table_reader_needs_a_visible_read_only_body(
    tmp_path, operation, safe, signature, arguments
):
    caller = extract(
        tmp_path,
        GETTER_CALL.replace("ACTION", f"lookup({arguments});").replace(
            "void start", f"int lookup({signature}); void start"
        ),
    )
    assert not providers([caller])[0]
    other = tmp_path / "other"
    other.mkdir()
    reader = extract(
        other,
        NATIVE_SYMBOLS + f"""
        extern void save(const void *);
        extern int strcmp(const char *, const char *);
        int lookup({signature}) {{ {operation} return 0; }}
        """,
    )
    rows, errors = providers([caller, reader])
    assert bool(rows) == safe
    assert bool(errors) != safe


@pytest.mark.parametrize(
    "arguments,prototype",
    [
        ('"port", p, n', "const char *, NativeSymbol *, unsigned"),
        ("p, n", "NativeSymbol *, unsigned"),
        ("p", "const NativeSymbol *"),
        ("(void *)p", "void *"),
        ("&p", "NativeSymbol **"),
    ],
)
def test_opaque_consumer_of_a_parameter_makes_selection_incomplete(tmp_path, arguments, prototype):
    code = NATIVE_SYMBOLS + f"""
    extern int external({prototype});
    static int install(NativeSymbol *p, unsigned n) {{ return external({arguments}); }}
    static int impl(void *env) {{ return 0; }}
    static NativeSymbol api[] = {{{{"read", impl, "()i", 0}}}};
    void start(void) {{ install(api, 1); }}
    """
    rows, errors = providers([extract(tmp_path, code)])
    assert not rows and "PROVIDER_UNRESOLVED" in {issue["code"] for issue in errors}


def test_indirect_getter_outside_a_proved_loop_cannot_modify_a_known_table(tmp_path):
    code = GETTER_CALL.replace(
        "ACTION",
        "unsigned (*select)(NativeSymbol **) = get_api; NativeSymbol *q; "
        "select(&q); q[0].symbol = 0;",
    )
    assert providers([extract(tmp_path, code)])[1]
