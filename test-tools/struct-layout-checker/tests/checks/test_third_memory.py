"""Additional copy and variadic consumers from the third review."""

import pytest
from ..ast_helpers import extract
from .helpers import BODY, fn


@pytest.mark.parametrize("copy", [True, False])
@pytest.mark.parametrize("align", [1, 4])
def test_guest_byte_declaration_never_proves_a_record_schema(copy, align):
    from .helpers import fixture, memory, pointer

    reg, guest, records = fixture()
    byte = pointer({"kind": "int", "size": 1, "align": 1, "signed": False})
    guest["params"][0] = byte
    reg["function"]["params"][1] = byte
    records["host:1"]["align"] = align
    reg["function"]["memory_evidence"] = [
        {
            "kind": "record_cast",
            "param": 0,
            "copy": copy,
            "copy_complete": True,
            "native_type": {"kind": "record", "record": "host:1"},
        }
    ]
    issues, _ = memory(reg, guest, records, records)
    assert any(e["status"] == "mismatch" for e in issues) == (not copy and align > 1)
    assert any(e["code"] == "MEMORY_ROLE" for e in issues) == (copy or align == 1)


@pytest.mark.parametrize("prefix", [True, False])
def test_copied_prefix_requires_a_unique_zero_offset_record(prefix):
    from .helpers import fixture, memory
    import copy

    reg, guest, records = fixture()
    native = copy.deepcopy(records)
    packet = copy.deepcopy(records["host:1"])
    packet["id"] = "packet"
    packet["size"] = 12
    packet["fields"] = [
        {
            "name": "head",
            "offset": 0 if prefix else 4,
            "type": {"kind": "record", "record": "host:1", "size": 4},
        }
    ]
    records["packet"] = packet
    guest["params"][0]["pointee"] = {"kind": "record", "record": "packet", "size": 12}
    reg["function"]["params"][1]["pointee"] = {"kind": "void"}
    reg["function"]["memory_evidence"] = [
        {
            "kind": "record_cast",
            "param": 0,
            "copy": True,
            "copy_complete": True,
            "native_type": {"kind": "record", "record": "host:1"},
        }
    ]
    issues, _ = memory(reg, guest, native, records)
    assert not any(e["status"] == "mismatch" for e in issues)
    assert any(e["status"] == "unverified" for e in issues) != prefix


@pytest.mark.parametrize("kind", ["record_cast", "unresolved_cast"])
def test_short_copy_never_proves_a_whole_record_mismatch(kind):
    from .helpers import fixture, memory
    import copy

    reg, guest, records = fixture()
    reg["function"]["params"][1]["pointee"] = {"kind": "void"}
    native = copy.deepcopy(records)
    native["host:1"]["size"] = 16
    reg["function"]["memory_evidence"] = [
        {
            "kind": kind,
            "param": 0,
            "copy": True,
            "copy_complete": False,
            "native_type": {"kind": "record", "record": "host:1"},
        }
    ]
    issues, checked = memory(reg, guest, native, records)
    assert issues and all(e["status"] == "unverified" for e in issues) and not checked


@pytest.mark.parametrize(
    "fmt,arg,safe",
    [
        ('"%x"', "(unsigned)(unsigned long)p", True),
        ('"%lx"', "(unsigned long)p", True),
        ('"%p"', "p", True),
        ('"%s"', "p", False),
    ],
)
def test_integer_address_argument_is_a_value(tmp_path, fmt, arg, safe):
    facts = extract(
        tmp_path,
        BODY + f"""
extern void output(const char *,...);
int wrap(void *env,Data *p) {{ output({fmt},{arg}); return p->value; }}
""",
    )
    assert (
        any(e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"])
        != safe
    )


@pytest.mark.parametrize(
    "use,safe",
    [
        ("message(11,(unsigned short)((__UINTPTR_TYPE__)typed))", True),
        ("message(11,typed)", False),
    ],
)
def test_integer_variadic_conversion_preserves_a_retained_alias(tmp_path, use, safe):
    facts = extract(
        tmp_path,
        BODY + f"""
extern void message(int,...);
int wrap(void *env,void *p) {{
    const Data *typed = p;
    {use};
    return typed->value;
}}
""",
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(item["kind"] == "record_cast" for item in evidence) == safe


@pytest.mark.parametrize("element", ["unsigned short", "unsigned"])
def test_member_scalar_copy_exposes_a_changed_width(tmp_path, element):
    facts = extract(
        tmp_path,
        BODY + f"""
extern void *memcpy(void *,const void *,__SIZE_TYPE__);
typedef struct {{ unsigned short items[4]; }} Input;
int wrap(void *env,Input *p) {{
 {element} items[4]; memcpy(items,p->items,sizeof(items)); return 0;
}}
""",
    )
    assert any(
        e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"]
    ) == (element == "unsigned")


@pytest.mark.parametrize("order", [False, True])
@pytest.mark.parametrize("other,valid", [("Item", True), ("float", False), ("unsigned char", True)])
def test_member_copy_propagates_type_conflicts_in_both_directions(tmp_path, order, other, valid):
    args = ["p->items", "data"]
    if order:
        args.reverse()
    facts = extract(
        tmp_path,
        BODY + f"""
typedef unsigned Item;
typedef struct {{ Item items[2]; }} Batch;
void wrap(void *env, Batch *p) {{
    {other} data[2];
    __builtin_memmove({args[0]}, {args[1]}, sizeof(data));
}}
""",
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(item["kind"] == "typed_reinterpretation" for item in evidence) != valid


@pytest.mark.parametrize("family,safe", [("scanf", False), ("printf", True)])
def test_variadic_forwarder_respects_scan_attributes(tmp_path, family, safe):
    facts = extract(
        tmp_path,
        BODY + f"""
#include <stdarg.h>
extern void sink(const char *,va_list) __attribute__((format({family},1,0)));
static void relay(const char *fmt,...) {{
 va_list list; va_start(list,fmt); sink(fmt,list); va_end(list);
}}
int wrap(void *env,Data *p) {{ relay("%p",p); return p->value; }}
""",
    )
    assert (
        any(e["kind"] == "typed_reinterpretation" for e in fn(facts, "wrap")["memory_evidence"])
        != safe
    )


@pytest.mark.parametrize(
    "target,valid", [("vswscanf", False), ("vfwscanf", False), ("relay_sink", True)]
)
def test_scan_family_cannot_borrow_a_percent_p_format(tmp_path, target, valid):
    facts = extract(
        tmp_path,
        BODY + f"""
#include <stdarg.h>
extern int {target}(const char *,va_list);
static void emit(const char *pattern,...) {{
    va_list values;
    va_start(values,pattern);
    {target}(pattern,values);
    va_end(values);
}}
int wrap(void *env,Data *p) {{ emit("%p",p); return p->value; }}
""",
        flags=("-fno-builtin",),
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(item["kind"] == "typed_reinterpretation" for item in evidence) != valid


@pytest.mark.parametrize("order", [False, True])
def test_alias_spelling_does_not_drop_in_place_alignment(order):
    from .helpers import fixture, memory
    import copy

    reg, guest, records = fixture()
    reg["function"]["params"][1]["pointee"] = {"kind": "void"}
    native = copy.deepcopy(records)
    records["host:1"]["align"] = 1
    accesses = [
        {
            "kind": "record_cast",
            "copy": True,
            "param": 0,
            "native_type": {"kind": "record", "record": "host:1", "spelling": "Header"},
        },
        {
            "kind": "record_cast",
            "param": 0,
            "native_type": {
                "kind": "record",
                "record": "host:1",
                "spelling": "const struct Header",
            },
        },
    ]
    reg["function"]["memory_evidence"] = accesses[::-1] if order else accesses
    issues, _ = memory(reg, guest, native, records)
    assert [e["code"] for e in issues] == ["LAYOUT_ALIGNMENT"]


@pytest.mark.parametrize("width", ["unsigned", "long long"])
@pytest.mark.parametrize("erased", ["void", "unsigned char"])
def test_duplicate_access_still_checks_the_helper_definition(tmp_path, width, erased):
    from utils.checks.bindings import providers
    from ..ast_helpers import NATIVE_SYMBOLS

    (tmp_path / "record.h").write_text(
        "typedef struct Row { VALUE n; } Row;\nint read_row(Row *r);\n"
    )
    other = tmp_path / "svc"
    other.mkdir()
    helper = extract(
        other,
        '#include "../record.h"\nint read_row(Row *r){return r->n;}',
        flags=("-DVALUE=" + width,),
    )
    caller = extract(
        tmp_path,
        NATIVE_SYMBOLS + """
#include "record.h"
static int wrap(void *env, ERASED *buf) {
    Row copy;
    __builtin_memcpy(&copy, buf, sizeof(copy));
    return read_row((Row *)buf);
}
static NativeSymbol symbols[] = {{"read",wrap,"(*)i",0}};
void setup(void){wasm_runtime_register_natives("port", symbols, 1);}
""",
        flags=("-DVALUE=unsigned", "-DERASED=" + erased),
    )
    rows, errors = providers([caller, helper], implementation=True)
    assert not errors
    uses = rows[0]["function"]["memory_evidence"]
    assert any(use["kind"] == "typed_reinterpretation" for use in uses) == (width != "unsigned")


@pytest.mark.parametrize(
    "guest_type,expected", [("unsigned char", 0), ("unsigned", 0), ("float", 2)]
)
def test_scalar_copy_preserves_byte_buffers_and_checks_typed_guests(tmp_path, guest_type, expected):
    from ..integration.cli_helpers import build_api, invoke

    guest = f"""
__attribute__((import_module("env"), import_name("api"))) extern int raw(unsigned, unsigned);
int load({guest_type} *p,unsigned n) {{ return raw((unsigned)p,n); }}
int run(void) {{ {guest_type} data[4]; return load(data, sizeof(data)); }}
"""
    native = """
#include <string.h>
int wrap(wasm_exec_env_t e, const void *buf, unsigned n) {
    unsigned value;
    if (n < sizeof(value)) return -1;
    memmove(&value, buf, sizeof(value));
    return value;
}
"""
    build_api(tmp_path, guest, native, "(*~)i")
    result = invoke(tmp_path, "check", "--implementation")
    assert result["exit_code"] == expected, result


@pytest.mark.parametrize(
    "first,expected",
    [("unsigned", "verified"), ("float", "unverified"), ("unsigned short", "unverified")],
)
def test_a_copied_scalar_can_be_the_first_member(tmp_path, first, expected):
    from ..integration.cli_helpers import build_api, invoke

    guest = f"""
typedef struct {{ {first} tag; unsigned data[3]; }} Packet;
__attribute__((import_module("env"), import_name("api"))) extern int raw(unsigned, unsigned);
int receive(Packet *p,unsigned n) {{ return raw((unsigned)p,n); }}
int run(void) {{ Packet data={{0}}; return receive(&data, sizeof(data)); }}
"""
    native = """
int wrap(wasm_exec_env_t e, const void *buf, unsigned n) {
    unsigned tag;
    if (n < sizeof(tag)) return -1;
    __builtin_memcpy(&tag, buf, sizeof(tag));
    return tag;
}
"""
    build_api(tmp_path, guest, native, "(*~)i")
    report = invoke(tmp_path, "check", "--implementation")
    assert report["imports"][0]["status"] == expected, report


@pytest.mark.parametrize("size", ["sizeof local", "1"])
@pytest.mark.parametrize("peer", ["&local", "slot()"])
def test_copy_into_object_or_typed_pointer_records_extent(tmp_path, size, peer):
    facts = extract(
        tmp_path,
        BODY + """
extern void *memcpy(void *,const void *,__SIZE_TYPE__);
extern Data *slot(void);
int wrap(void *env,void *p) { Data local; memcpy(PEER,p,EXTENT); return 0; }
""".replace("PEER", peer).replace("EXTENT", size),
    )
    casts = [e for e in fn(facts, "wrap")["memory_evidence"] if e["kind"] == "record_cast"]
    assert len(casts) == 1
    assert casts[0]["copy_complete"] == (size == "sizeof local")


@pytest.mark.parametrize("declaration", ["struct Slot", "unsigned"])
def test_copy_from_a_pointer_with_incomplete_or_unknown_extent(tmp_path, declaration):
    facts = extract(
        tmp_path,
        BODY + f"""
struct Slot;
extern void *memmove(void *,const void *,__SIZE_TYPE__);
int wrap(void *env,void *p,{declaration} *local,unsigned n) {{
 memmove(p,local,n); return 0;
}}
""",
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert not any(e.get("copy_complete") for e in evidence)
