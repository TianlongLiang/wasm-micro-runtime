"""Copy and variadic evidence from ordinary C access patterns."""

import pytest

from utils.checks.bindings import providers

from ..ast_helpers import NATIVE_SYMBOLS, extract
from .helpers import BODY, fn

COPY = "extern void *memcpy(void *, const void *, __SIZE_TYPE__);\n"


@pytest.mark.parametrize("element", ["char", "unsigned char", "void", "unsigned"])
def test_character_copy_carries_no_layout(tmp_path, element):
    facts = extract(
        tmp_path,
        BODY + COPY + f"""
int wrap(void *env, const void *input) {{
 {element} *output = ({element} *)env;
 memcpy(output, input, 4);
 return 0;
}}
""",
    )
    assert not any(
        e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"]
    )


@pytest.mark.parametrize("small", ["char", "unsigned char", "_Bool", "unsigned short"])
def test_copy_needs_two_nonbyte_types(tmp_path, small):
    code = BODY + COPY + f"""
void wrap(void *env, unsigned *p, {small} *other) {{
    memcpy(other, p, sizeof(*p));
}}
"""
    evidence = fn(extract(tmp_path, code), "wrap")["memory_evidence"]
    assert any(e["kind"] == "typed_reinterpretation" for e in evidence) == (
        small == "unsigned short"
    )


@pytest.mark.parametrize("direction", [0, 1])
@pytest.mark.parametrize("other", ["Data", "struct Other"])
def test_copy_direction_keeps_typed_accesses(tmp_path, direction, other):
    args = ["p", "&local"]
    if direction:
        args.reverse()
    facts = extract(
        tmp_path,
        BODY
        + COPY
        + "struct Other { unsigned short a,b; };"
        + f"int wrap(void *env,Data *p) {{ {other} local; memcpy({args[0]},{args[1]},sizeof(local)); return 0; }}",
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert not any(e["kind"] == "typed_reinterpretation" for e in evidence)
    assert any(e["kind"] == "record_cast" and e.get("copy") for e in evidence) == (other != "Data")


@pytest.mark.parametrize("other", ["Data", "struct Legacy"])
@pytest.mark.parametrize("direction", [0, 1])
def test_copy_preserves_the_element_of_a_decayed_array(tmp_path, other, direction):
    args = ["p", "local"]
    if direction:
        args.reverse()
    code = BODY + COPY + f"""
struct Legacy {{ unsigned short value, flags; }};
void wrap(void *env, Data *p) {{
    {other} local[2];
    memcpy({args[0]}, {args[1]}, sizeof(local));
}}
"""
    evidence = fn(extract(tmp_path, code), "wrap")["memory_evidence"]
    assert not any(e["kind"] == "typed_reinterpretation" for e in evidence)
    assert any(e["kind"] == "record_cast" and e.get("copy") for e in evidence) == (other != "Data")


@pytest.mark.parametrize("other", ["unsigned short", "unsigned"])
@pytest.mark.parametrize("direction", [0, 1])
def test_member_copy_exposes_element_records(tmp_path, other, direction):
    args = ["p->items", "local.items"]
    if direction:
        args.reverse()
    facts = extract(
        tmp_path,
        BODY + COPY + f"""
typedef struct {{ unsigned short a,b; }} Item;
typedef struct {{ {other} a,b; }} Other;
typedef struct {{ Item items[3]; }} Input;
int wrap(void *env,Input *p) {{
 struct {{ Other items[3]; }} local;
 memcpy({args[0]},{args[1]},sizeof(local.items));
 return 0;
}}
""",
    )
    assert any(e["kind"] == "member_copy" for e in fn(facts, "wrap")["memory_evidence"])


@pytest.mark.parametrize(
    "member",
    [
        "p->items",
        "(*p).items",
        "p->items + 1",
        "1 + p->items",
        "&p->items[1]",
        "saved",
    ],
)
def test_member_copy_follows_pointer_addresses(tmp_path, member):
    facts = extract(
        tmp_path,
        BODY + COPY + f"""
typedef struct {{ unsigned short x,y; }} Item;
typedef struct {{ unsigned x,y; }} Other;
typedef struct {{ Item items[4]; }} Input;
int wrap(void *env,Input *p) {{
 Other out[3];
 Item *saved=p->items+1;
 memcpy(out,{member},sizeof(out));
 return 0;
}}
""",
    )
    assert any(e["kind"] == "member_copy" for e in fn(facts, "wrap")["memory_evidence"])


def test_member_copy_preserves_bytes_with_a_stricter_local_alignment(tmp_path):
    from ..integration.cli_helpers import build_api, invoke

    guest = """
typedef struct __attribute__((packed)){unsigned short x,y;} Item;
typedef struct {Item items[3];} Seq;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned);
static int typed(Seq *p){return raw((unsigned)p);}
__attribute__((export_name("run"))) int run(void){Seq seq={0};return typed(&seq);}
"""
    native = """
#include <string.h>
typedef struct __attribute__((packed)){unsigned short x,y;} Item;
typedef struct __attribute__((aligned(4))){unsigned short x,y;} Other;
typedef struct {Item items[3];} Seq;
int wrap(wasm_exec_env_t env,Seq *p) {
 Other local[3];
 memcpy(local,p->items,sizeof(local));
 return local[0].y;
}
"""
    build_api(tmp_path, guest, native, "(*)i")
    report = invoke(tmp_path, "check", "--implementation")
    assert report["exit_code"] == 0, report
    assert report["imports"][0]["status"] == "verified"


@pytest.mark.parametrize("other", ["Data", "unsigned", "unsigned char"])
@pytest.mark.parametrize("direction", [0, 1])
def test_erased_copy_observes_records_and_wide_scalars(tmp_path, other, direction):
    args = ["p", "&local"]
    if direction:
        args.reverse()
    facts = extract(
        tmp_path,
        BODY
        + COPY
        + f"int wrap(void *env,void *p) {{ {other} local; memcpy({args[0]},{args[1]},sizeof(local)); return 0; }}",
    )
    assert any(e["kind"] == "record_cast" for e in fn(facts, "wrap")["memory_evidence"]) == (
        other in ("Data", "unsigned")
    )


@pytest.mark.parametrize("direction", [0, 1])
@pytest.mark.parametrize("copy", [True, False])
@pytest.mark.parametrize("layout", ["same", "different"])
def test_copy_uses_local_alignment_and_preserves_layout_checks(tmp_path, direction, copy, layout):
    from ..integration.cli_helpers import build_api, invoke

    guest = """
typedef struct __attribute__((packed)){unsigned a,b;} Data;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned);
static int typed(Data *p){return raw((unsigned)p);}
__attribute__((export_name("run"))) int run(void){Data data={1,2};return typed(&data);}
"""
    fields = "unsigned a,b;" if layout == "same" else "unsigned short a,b; unsigned tail;"
    args = ["&local", "p"]
    if direction:
        args.reverse()
    access = f"memcpy({args[0]},{args[1]},sizeof(local)); return local.b;"
    if not copy:
        access = "return ((Data *)p)->b;"
    native = "#include <string.h>\ntypedef struct {" + fields + "} Data;\n"
    native += "int wrap(wasm_exec_env_t env,void *p){Data local={0};" + access + "}"
    build_api(tmp_path, guest, native, "(*)i")
    report = invoke(tmp_path, "check", "--implementation")
    assert report["exit_code"] == (0 if copy and layout == "same" else 1), report
    codes = {f["code"] for f in report["findings"]}
    assert ("LAYOUT_ALIGNMENT" in codes) != copy
    if layout == "different":
        assert "LAYOUT" in codes


def test_copy_into_record_does_not_hide_an_unknown_buffer_consumer(tmp_path):
    facts = extract(
        tmp_path,
        NATIVE_SYMBOLS + BODY + COPY + """
extern void consume(void *);
int wrap(void *env,void *p) {
 Data local;
 memcpy(&local,p,sizeof(local));
 consume(p);
 return local.value;
}
static NativeSymbol table[]={{"read",wrap,"(*)i",0}};
void install(void){wasm_runtime_register_natives("port",table,1);}
""",
    )
    rows, errors = providers([facts], implementation=True)
    assert not errors
    assert any(e["kind"] == "unresolved_cast" for e in rows[0]["function"]["memory_evidence"])


@pytest.mark.parametrize("consumer", ["consume(p)", "consume((void *)p)"])
def test_copy_needs_known_uses_even_with_explicit_pointer_conversion(tmp_path, consumer):
    facts = extract(
        tmp_path,
        NATIVE_SYMBOLS + BODY + COPY + f"""
extern void consume(void *);
int wrap(void *env,void *p) {{
 Data local;
 memcpy(&local,p,sizeof(local));
 {consumer};
 return local.value;
}}
static NativeSymbol table[]={{{{"read",wrap,"(*)i",0}}}};
void install(void){{wasm_runtime_register_natives("port",table,1);}}
""",
    )
    rows, errors = providers([facts], implementation=True)
    assert not errors
    assert any(e["kind"] == "unresolved_cast" for e in rows[0]["function"]["memory_evidence"])


def test_copy_does_not_hide_an_indirect_consumer(tmp_path):
    facts = extract(
        tmp_path,
        NATIVE_SYMBOLS + BODY + COPY + """
int wrap(void *env,void *p,void (*consume)(void *)) {
 Data local;
 memcpy(&local,p,sizeof(local));
 consume(p);
 return local.value;
}
static NativeSymbol table[]={{"read",wrap,"(**)i",0}};
void install(void){wasm_runtime_register_natives("port",table,1);}
""",
    )
    rows, errors = providers([facts], implementation=True)
    assert not errors
    assert any(e["kind"] == "unresolved_cast" for e in rows[0]["function"]["memory_evidence"])


@pytest.mark.parametrize(
    "declaration,argument,safe",
    [
        ("extern void device(int,...);", "device(1,p)", False),
        ("extern void trace(const char *,...);", 'trace("%p",p)', True),
        ("extern void trace(const char *,...);", 'trace("%s",p)', False),
        ("extern void trace(const char *,...);", 'trace("%n",p)', False),
        ("extern void trace(const char *,...);", 'trace("%%p %s",p)', False),
        ("extern void trace(const char *,...);", 'trace("%u %p",1,p)', True),
        ("extern void trace(const char *,...);", 'trace("%*s %p",1,"",p)', True),
    ],
)
def test_variadic_pointer_values_require_logging_evidence(tmp_path, declaration, argument, safe):
    facts = extract(
        tmp_path,
        NATIVE_SYMBOLS + BODY + declaration + f"""
int wrap(void *env,void *p) {{
 Data *typed=p;
 {argument};
 return typed->value;
}}
static NativeSymbol table[]={{{{"read",wrap,"(*)i",0}}}};
void install(void){{wasm_runtime_register_natives("port",table,1);}}
""",
    )
    rows, errors = providers([facts], implementation=True)
    assert not errors
    assert any(e["kind"] == "record_cast" for e in rows[0]["function"]["memory_evidence"]) == safe


@pytest.mark.parametrize(
    "declaration,call,safe",
    [
        (
            "extern void trace(const char *,...) __attribute__((format(printf,1,2)));",
            'trace("%s",p)',
            False,
        ),
        (
            "extern void trace(const char *,...) __attribute__((format(printf,1,2)));",
            'trace("%n",(int *)p)',
            False,
        ),
        (
            "extern void trace(const char *,...) __attribute__((format(printf,1,2)));",
            'trace("%p",p)',
            True,
        ),
        ("extern void device(int,...);", "device(1,(void *)p)", False),
        (
            """#include <stdarg.h>
void trace(const char *fmt,...) {
 va_list list;
 va_start(list,fmt);
 int *data=va_arg(list,int *);
 *data=1;
 va_end(list);
}
""",
            'trace("%p",p)',
            False,
        ),
    ],
)
def test_logging_evidence_respects_format_and_visible_consumers(tmp_path, declaration, call, safe):
    facts = extract(
        tmp_path,
        NATIVE_SYMBOLS + BODY + declaration + f"""
int wrap(void *env,void *p) {{
 Data *typed=p;
 {call};
 return typed->value;
}}
static NativeSymbol table[]={{{{"read",wrap,"(*)i",0}}}};
void install(void){{wasm_runtime_register_natives("port",table,1);}}
""",
    )
    rows, errors = providers([facts], implementation=True)
    assert not errors
    assert any(e["kind"] == "record_cast" for e in rows[0]["function"]["memory_evidence"]) == safe


def test_deferred_logging_forwards_the_builtin_list_through_a_typedef(tmp_path):
    facts = extract(
        tmp_path,
        NATIVE_SYMBOLS + BODY + """
#include <stdarg.h>
typedef va_list Arguments;
extern void submit(const char *,Arguments);
static void deferred(const char *fmt,...) {
 Arguments args;
 va_start(args,fmt);
 submit(fmt,args);
 va_end(args);
}
int wrap(void *env,void *p) {
 Data *typed=p;
 deferred("%p",1,p);
 return typed->value;
}
static NativeSymbol table[]={{"read",wrap,"(*)i",0}};
void install(void){wasm_runtime_register_natives("port",table,1);}
""",
    )
    rows, errors = providers([facts], implementation=True)
    assert not errors
    assert any(e["kind"] == "record_cast" for e in rows[0]["function"]["memory_evidence"])


@pytest.mark.parametrize(
    "call,safe",
    [
        ('trace("%p",p)', True),
        ("device(7,p)", False),
        ("device(7,(void *)p)", False),
    ],
)
def test_typed_pointer_still_needs_a_recognized_variadic_consumer(tmp_path, call, safe):
    facts = extract(
        tmp_path,
        BODY + f"""
extern void trace(const char *, ...);
extern int device(int, ...);
int wrap(void *env, Data *p) {{
    {call};
    return p->value;
}}
""",
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(e["kind"] == "typed_reinterpretation" for e in evidence) != safe


@pytest.mark.parametrize("middle,valid", [("__UINTPTR_TYPE__", True), ("unsigned char", False)])
def test_integer_roundtrip_retains_all_pointer_bits(tmp_path, middle, valid):
    facts = extract(
        tmp_path,
        BODY + f"""
int wrap(void *env,void *p) {{
 const Data *typed=(const Data *)({middle})p;
 return typed->value;
}}
""",
    )
    assert any(e["kind"] == "record_cast" for e in fn(facts, "wrap")["memory_evidence"]) == valid


@pytest.mark.parametrize(
    "source", ["(__UINTPTR_TYPE__)p", "(__UINTPTR_TYPE__)p+1", "(unsigned char)(__UINTPTR_TYPE__)p"]
)
def test_integer_recovery_requires_a_complete_lossless_roundtrip(tmp_path, source):
    facts = extract(
        tmp_path,
        BODY + f"""
int wrap(void *env,void *p) {{
 Data *typed=(Data *)({source});
 return typed->value;
}}
""",
    )
    assert any(e["kind"] == "record_cast" for e in fn(facts, "wrap")["memory_evidence"]) == (
        source == "(__UINTPTR_TYPE__)p"
    )


@pytest.mark.parametrize("change", ["saved=other;", "if (env) saved=other;"])
def test_pointer_cast_still_requires_an_unchanged_alias(tmp_path, change):
    facts = extract(
        tmp_path,
        BODY + f"""
int wrap(void *env,void *p,void *other) {{
 void *saved=p;
 {change}
 Data *typed=(Data *)saved;
 return typed->value;
}}
""",
    )
    assert not any(e["kind"] == "record_cast" for e in fn(facts, "wrap")["memory_evidence"])


@pytest.mark.parametrize("source", ["(__UINTPTR_TYPE__)p", "p"])
def test_helper_parameter_mapping_never_maps_an_integer_to_a_pointer(tmp_path, source):
    facts = extract(
        tmp_path,
        BODY + f"""
extern int use(unsigned long);
int wrap(void *env,void *p) {{
 return use((unsigned long)({source}));
}}
""",
    )
    assert not any(e["kind"] == "helper_call" for e in fn(facts, "wrap")["memory_evidence"])
