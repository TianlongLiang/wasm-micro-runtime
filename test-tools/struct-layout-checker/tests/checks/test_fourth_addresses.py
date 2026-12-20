"""Integer addresses retain their memory role in visible consumers."""

import pytest
from ..ast_helpers import extract
from .helpers import BODY, fn


@pytest.mark.parametrize("variadic", [False, True])
@pytest.mark.parametrize(
    "consumer,unsafe",
    [
        ("return ((Other *)address)->extra;", True),
        ("__UINTPTR_TYPE__ alias = address; return ((Other *)alias)->extra;", True),
        ("return address != 0;", False),
        ("saved = address; return 0;", False),
        ("return ((Other *)other)->extra;", False),
    ],
)
def test_integer_address_visible_consumer(tmp_path, variadic, consumer, unsafe):
    signature = "int op, ..." if variadic else "__UINTPTR_TYPE__ address, __UINTPTR_TYPE__ other"
    setup = (
        """__builtin_va_list args; __builtin_va_start(args, op);
__UINTPTR_TYPE__ address = __builtin_va_arg(args,__UINTPTR_TYPE__);
__UINTPTR_TYPE__ other = __builtin_va_arg(args,__UINTPTR_TYPE__);
__builtin_va_end(args);"""
        if variadic
        else ""
    )
    args = "0, (__UINTPTR_TYPE__)p, 0" if variadic else "(__UINTPTR_TYPE__)p, 0"
    facts = extract(
        tmp_path,
        BODY + f"""
typedef struct {{ unsigned value, extra; }} Other;
static __UINTPTR_TYPE__ saved;
static int consume({signature}) {{ {setup} {consumer} }}
int wrap(void *env, Data *p) {{ return consume({args}); }}
""",
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(e["kind"] == "typed_reinterpretation" for e in evidence) == unsafe


@pytest.mark.parametrize("alias", [False, True])
def test_integer_address_forwarded_to_visible_body(tmp_path, alias):
    argument = "address" if alias else "(__UINTPTR_TYPE__)p"
    setup = "__UINTPTR_TYPE__ address = (__UINTPTR_TYPE__)p;" if alias else ""
    facts = extract(
        tmp_path,
        BODY + f"""
static int read_address(__UINTPTR_TYPE__ a) {{ return ((Data *)a)->value; }}
static int consume(__UINTPTR_TYPE__ a) {{ return read_address(a); }}
int wrap(void *env, Data *p) {{ {setup} return consume({argument}); }}
""",
    )
    assert any(e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"])


@pytest.mark.parametrize(
    "setup,argument",
    [
        (
            "struct Msg { __UINTPTR_TYPE__ value; } msg; msg.value = (__UINTPTR_TYPE__)p;",
            "msg.value",
        ),
        ("struct Msg { __UINTPTR_TYPE__ value; } msg = { (__UINTPTR_TYPE__)p };", "msg.value"),
        ("__UINTPTR_TYPE__ address = op ? (__UINTPTR_TYPE__)p : (__UINTPTR_TYPE__)q;", "address"),
    ],
)
def test_integer_address_stored_before_call(tmp_path, setup, argument):
    facts = extract(
        tmp_path,
        BODY + f"""
static int consume(__UINTPTR_TYPE__ a) {{ return ((Data *)a)->value; }}
int wrap(void *env, Data *p, Data *q, int op) {{ {setup} return consume({argument}); }}
""",
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(e["kind"] == "typed_reinterpretation" and e["param"] == 0 for e in evidence)
    if "op ?" in setup:
        assert any(e["kind"] == "typed_reinterpretation" and e["param"] == 1 for e in evidence)


@pytest.mark.parametrize("pointer", [False, True])
def test_integer_address_in_message_consumed_by_visible_body(tmp_path, pointer):
    typ = "Message *" if pointer else "Message "
    field = "m->address" if pointer else "m.address"
    argument = "&m" if pointer else "m"
    facts = extract(
        tmp_path,
        BODY + f"""
typedef struct {{ __UINTPTR_TYPE__ address; }} Message;
static int consume({typ} m) {{ return ((Data *){field})->value; }}
int wrap(void *env, Data *p) {{
    Message m; m.address = (__UINTPTR_TYPE__)p;
    return consume({argument});
}}
""",
    )
    assert any(e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"])


@pytest.mark.parametrize("variadic", [False, True])
def test_unrelated_branch_keeps_integer_argument_slots_distinct(tmp_path, variadic):
    signature = "int op, ..." if variadic else "__UINTPTR_TYPE__ address, __UINTPTR_TYPE__ other"
    setup = (
        """__builtin_va_list ap; __builtin_va_start(ap,op);
    __UINTPTR_TYPE__ address=__builtin_va_arg(ap,__UINTPTR_TYPE__);
    __UINTPTR_TYPE__ other=__builtin_va_arg(ap,__UINTPTR_TYPE__);
    __builtin_va_end(ap);"""
        if variadic
        else ""
    )
    arguments = "0,(__UINTPTR_TYPE__)p,0" if variadic else "(__UINTPTR_TYPE__)p,0"
    facts = extract(
        tmp_path,
        BODY + f"""
    static int consume({signature}) {{ {setup}
      if (!other) return address != 0;
      return ((Data *)other)->value;
    }}
    int wrap(void *env,Data *p) {{ return consume({arguments}); }}
    """,
    )
    assert not any(
        e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"]
    )


def test_record_pointer_is_not_an_integer_address_argument(tmp_path):
    facts = extract(
        tmp_path,
        BODY + """
    typedef struct { unsigned flags; __UINTPTR_TYPE__ opaque; } Message;
    static int consume(const Message *p) { return ((Data *)p->opaque)->value; }
    int wrap(void *env,const Message *p) { return consume(p); }
    """,
    )
    assert not any(
        e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"]
    )


def test_conditional_va_arg_declaration_keeps_slots_uncertain(tmp_path):
    facts = extract(
        tmp_path,
        BODY + """
static int consume(int op, ...) {
    __builtin_va_list ap; __builtin_va_start(ap,op);
    if (op) { __UINTPTR_TYPE__ skip = __builtin_va_arg(ap,__UINTPTR_TYPE__); }
    __UINTPTR_TYPE__ address = __builtin_va_arg(ap,__UINTPTR_TYPE__);
    __builtin_va_end(ap);
    return ((Data *)address)->value;
}
int wrap(void *env,Data *p,int op) { return consume(op,(__UINTPTR_TYPE__)p,0); }
""",
    )
    assert any(e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"])


@pytest.mark.parametrize("variadic", [False, True])
@pytest.mark.parametrize("unsafe", [False, True])
@pytest.mark.parametrize("forward", [False, True])
def test_address_consumption_in_selected_other_unit(tmp_path, variadic, unsafe, forward):
    from utils.checks.bindings import providers
    from ..ast_helpers import NATIVE_SYMBOLS

    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    signature = "int op,..." if variadic else "__UINTPTR_TYPE__ address"
    setup = (
        """__builtin_va_list ap; __builtin_va_start(ap,op);
    __UINTPTR_TYPE__ address=__builtin_va_arg(ap,__UINTPTR_TYPE__);
    __builtin_va_end(ap);"""
        if variadic
        else ""
    )
    use = "((Data *)address)->value" if unsafe else "address != 0"
    call = "consume(0,address)" if variadic else "consume(address)"
    helper = f"int consume({signature}) {{ {setup} return {use}; }}"
    if forward:
        helper += f"int relay(__UINTPTR_TYPE__ address) {{ return {call}; }}"
        declaration, wrapper_call = "int relay(__UINTPTR_TYPE__);", "relay((__UINTPTR_TYPE__)p)"
    else:
        declaration = f"int consume({signature});"
        wrapper_call = (
            "consume(0,(__UINTPTR_TYPE__)p)" if variadic else "consume((__UINTPTR_TYPE__)p)"
        )
    caller = BODY + NATIVE_SYMBOLS + declaration + f"""
int wrapper(void *env,Data *p) {{ return {wrapper_call}; }}
static NativeSymbol symbols[] = {{ {{"api",wrapper,"(*)i",0}} }};
void install(void) {{ wasm_runtime_register_natives("env",symbols,1); }}
"""
    rows, issues = providers([extract(a, caller), extract(b, BODY + helper)], implementation=True)
    assert not issues
    evidence = rows[0]["function"]["memory_evidence"]
    assert any(e["kind"] == "typed_reinterpretation" for e in evidence) == unsafe


@pytest.mark.parametrize("visible", [False, True])
def test_cross_unit_integer_forwarding_keeps_argument_identity(tmp_path, visible):
    from utils.checks.bindings import providers
    from ..ast_helpers import NATIVE_SYMBOLS

    a, b, c = (tmp_path / name for name in ("a", "b", "c"))
    for directory in (a, b, c):
        directory.mkdir()
    caller = BODY + NATIVE_SYMBOLS + """
extern int relay(__UINTPTR_TYPE__,__UINTPTR_TYPE__);
int wrapper(void *env,Data *p,Data *q) { return relay((__UINTPTR_TYPE__)q,(__UINTPTR_TYPE__)p); }
static NativeSymbol symbols[] = {{"api",wrapper,"(**)i",0}};
void install(void) { wasm_runtime_register_natives("env",symbols,1); }
"""
    relay = BODY + """
extern int consume(__UINTPTR_TYPE__,__UINTPTR_TYPE__);
int relay(__UINTPTR_TYPE__ a,__UINTPTR_TYPE__ b) { return consume(b,a); }
"""
    consumer = BODY + """
int consume(__UINTPTR_TYPE__ a,__UINTPTR_TYPE__ b) { return ((Data *)a)->value; }
"""
    selected = [extract(a, caller), extract(b, relay)]
    if visible:
        selected.append(extract(c, consumer))
    rows, issues = providers(selected, implementation=True)
    assert not issues
    marked = {
        e["param"]
        for e in rows[0]["function"]["memory_evidence"]
        if e["kind"] == "typed_reinterpretation"
    }
    assert marked == ({0} if visible else set())


def test_integer_address_consumed_as_pointer_va_arg(tmp_path):
    facts = extract(
        tmp_path,
        BODY + """
static int consume(int op,...) {
    __builtin_va_list ap; __builtin_va_start(ap,op);
    const Data *data = __builtin_va_arg(ap,const Data *);
    __builtin_va_end(ap); return data->value;
}
int wrap(void *env,Data *p) { return consume(0,(__UINTPTR_TYPE__)p); }
""",
    )
    assert any(e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"])


@pytest.mark.parametrize(
    "use",
    [
        "sizeof(((Data *)a)->value)",
        "__builtin_choose_expr(1, a != 0, ((Data *)a)->value)",
        "_Generic(1, int: a != 0, default: ((Data *)a)->value)",
    ],
)
def test_unevaluated_conversion_does_not_read_an_integer_address(tmp_path, use):
    facts = extract(
        tmp_path,
        BODY + f"""
static int consume(__UINTPTR_TYPE__ a) {{ return {use}; }}
int wrap(void *env,Data *p) {{ return consume((__UINTPTR_TYPE__)p); }}
""",
    )
    assert not any(
        e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"]
    )


def test_logging_does_not_override_offset_translation(tmp_path):
    from utils.checks.bindings import providers
    from utils.checks.implementation import check_memory
    from ..ast_helpers import NATIVE_SYMBOLS
    from .helpers import pointer

    facts = extract(
        tmp_path,
        NATIVE_SYMBOLS + BODY + """
extern void log_number(unsigned);
static int wrap(wasm_exec_env_t env, unsigned p) {
    log_number(p);
    Data *data = (Data *)wasm_runtime_addr_app_to_native(env, p);
    return data->value;
}
static NativeSymbol table[]={{"api",wrap,"(i)i",0}};
void install(void) { wasm_runtime_register_natives("env",table,1); }
""",
    )
    (row,), errors = providers([facts], implementation=True)
    assert not errors
    target = next(
        e["native_type"] for e in row["function"]["memory_evidence"] if e["kind"] == "offset"
    )
    issues, records = check_memory(row, {"params": [pointer(target)]}, facts, facts)
    assert not issues and records
