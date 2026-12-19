"""Trace address translations from raw arguments, record fields and return values."""

import copy

import pytest

from ..ast_helpers import extract
from .helpers import BODY, fixture, fn, memory


def test_body_buffer_array_offset_and_handle(tmp_path):
    facts = extract(
        tmp_path,
        BODY
        + """
int bytes(wasm_exec_env_t env, void *data, unsigned n) {
    return wasm_runtime_validate_native_addr(env, data, (unsigned long long)n);
}
int array(wasm_exec_env_t env, Data *data, unsigned n) {
    unsigned long long size = sizeof(Data) * (unsigned long long)n;
    return wasm_runtime_validate_native_addr(env, data, size);
}
int offset(wasm_exec_env_t env, unsigned p) {
    Data *data = (Data *)wasm_runtime_addr_app_to_native(env, p);
    return data->value;
}
int handle(wasm_exec_env_t env, void *p) {
    return wasm_runtime_addr_native_to_app(env, p);
}
int discarded(wasm_exec_env_t env, void *p) { (void)p; return 0; }
int aliased_handle(wasm_exec_env_t env, void *p) {
    void *q = p;
    int value = *(int *)q;
    return value + wasm_runtime_addr_native_to_app(env, q);
}
int read_handle(wasm_exec_env_t env, void *p) {
    int value = *(int *)p;
    return value + wasm_runtime_addr_native_to_app(env, p);
}
""",
    )
    for name, kind in [
        ("bytes", "buffer"),
        ("array", "record_array"),
        ("offset", "offset"),
        ("handle", "opaque_handle"),
        ("discarded", "opaque_handle"),
    ]:
        evidence = fn(facts, name)["memory_evidence"]
        assert evidence[0]["kind"] == kind
        assert evidence[0]["param"] == 0
    assert fn(facts, "bytes")["memory_evidence"][0]["length_param"] == 1
    assert len(fn(facts, "bytes")["memory_evidence"]) == 1
    assert fn(facts, "array")["memory_evidence"][0]["count_param"] == 1
    assert fn(facts, "offset")["memory_evidence"][0]["native_type"]["kind"] == "record"
    for name in ("read_handle", "aliased_handle"):
        assert fn(facts, name)["memory_evidence"] == [{"param": 0, "kind": "unresolved_cast"}]


def test_offset_fields_require_address_translation(tmp_path):
    facts = extract(
        tmp_path,
        BODY
        + """
struct IO { unsigned buf_offset; unsigned len; };
int io(wasm_exec_env_t env, struct IO *p) {
    unsigned offset = p->buf_offset;
    return !!wasm_runtime_addr_app_to_native(env, offset);
}
""",
    )
    evidence = fn(facts, "io")["memory_evidence"]
    assert evidence[0]["offset_field"] == "buf_offset"
    assert evidence[0]["record"].endswith(":IO")


def test_field_order_and_width_alone_do_not_infer_offsets():
    reg, guest, records = fixture()
    native = copy.deepcopy(records)
    gr = copy.deepcopy(records)
    native["host:1"]["fields"][0]["name"] = "buf_offset"
    gr["host:1"]["fields"][0] = {"name": "buf", "offset": 0, "type": {"kind": "pointer", "size": 4}}
    assert memory(reg, guest, native, gr)[0]
    reg["function"]["memory_evidence"] = [
        {
            "record": "host:1",
            "offset_param": 0,
            "offset_field": "buf_offset",
            "offset_use": "conversion",
        }
    ]
    assert memory(reg, guest, native, gr)[0] == []


def test_body_offset_cast_compares_the_observed_record():
    reg, guest, records = fixture()
    reg["signature"] = "(ii)i"
    reg["function"]["params"][1] = {"kind": "int", "size": 4, "signed": False}
    reg["function"]["memory_evidence"] = [
        {
            "param": 0,
            "kind": "offset",
            "native_type": {"kind": "record", "record": "host:1", "size": 4},
        }
    ]
    assert memory(reg, guest, records, records)[0] == []
    changed = copy.deepcopy(records)
    changed["host:1"]["fields"][0]["type"]["size"] = 8
    assert any(f["status"] == "mismatch" for f in memory(reg, guest, changed, records)[0])


def test_address_checks_do_not_turn_handles_into_memory_reads(tmp_path):
    facts = extract(
        tmp_path,
        BODY
        + """
int checked_handle(wasm_exec_env_t env, void *p) {
    if (p && !wasm_runtime_validate_native_addr(env, p, 1)) return 0;
    return wasm_runtime_addr_native_to_app(env, p);
}
int null_checked(wasm_exec_env_t env, void *p) {
    if (p == (void *)0) return 0;
    if (!wasm_runtime_validate_native_addr(env, p, sizeof(unsigned))) return 0;
    return wasm_runtime_addr_native_to_app(env, p);
}
int checked_read(wasm_exec_env_t env, void *p) {
    if (p && !wasm_runtime_validate_native_addr(env, p, 1)) return 0;
    return *(int *)p + wasm_runtime_addr_native_to_app(env, p);
}
""",
    )
    for name in ("checked_handle", "null_checked"):
        assert any(e.get("kind") == "opaque_handle" for e in fn(facts, name)["memory_evidence"])
    assert not any(
        e.get("kind") == "opaque_handle" for e in fn(facts, "checked_read")["memory_evidence"]
    )


def test_returned_offsets_require_every_return_to_be_converted_or_zero(tmp_path):
    facts = extract(
        tmp_path,
        BODY
        + """
unsigned valid(wasm_exec_env_t env, void *p, unsigned n) {
    unsigned offset = wasm_runtime_addr_native_to_app(env, p);
    if (!n) return 0;
    return offset;
}
unsigned mixed(wasm_exec_env_t env, void *p, unsigned n) {
    if (n) return n;
    return wasm_runtime_addr_native_to_app(env, p);
}
unsigned changed(wasm_exec_env_t env, void *p, unsigned n) {
    unsigned offset = wasm_runtime_addr_native_to_app(env, p);
    offset = n;
    return offset;
}
unsigned conditional(wasm_exec_env_t env, void *p) {
    return p ? wasm_runtime_addr_native_to_app(env, p) : 0;
}
extern void mutate(unsigned *);
unsigned escaped(wasm_exec_env_t env, void *p) {
    unsigned offset = wasm_runtime_addr_native_to_app(env, p);
    mutate(&offset);
    return offset;
}
unsigned truncated(wasm_exec_env_t env, void *p) {
    unsigned char offset = wasm_runtime_addr_native_to_app(env, p);
    return offset;
}
unsigned arbitrary(wasm_exec_env_t env, void *p) { return 42; }
""",
    )
    for name in ("valid", "conditional"):
        assert {"kind": "result_offset"} in fn(facts, name)["memory_evidence"]
    for name in ("mixed", "changed", "escaped", "truncated", "arbitrary"):
        assert {"kind": "result_offset"} not in fn(facts, name)["memory_evidence"]


def test_pointer_result_requires_four_byte_conversion_and_byte_pointee():
    reg, guest, records = fixture()
    guest["result"] = {"kind": "pointer", "size": 4, "pointee": {"kind": "void"}}
    reg["function"]["result"] = {"kind": "int", "size": 4}
    assert any(f.get("path") == "result" for f in memory(reg, guest, records, records)[0])
    reg["function"]["memory_evidence"] = [{"kind": "result_offset"}]
    assert memory(reg, guest, records, records)[0] == []
    reg["function"]["result"]["size"] = 8
    assert any(f.get("path") == "result" for f in memory(reg, guest, records, records)[0])
    reg["function"]["result"]["size"] = 4
    guest["result"]["pointee"] = {"kind": "record", "record": "host:1"}
    assert any(f.get("path") == "result" for f in memory(reg, guest, records, records)[0])


def test_real_builtin_address_handles_and_returns(linux_wrappers):
    unit = linux_wrappers["libc_builtin_wrapper.c"]
    for name in ("free_wrapper", "realloc_wrapper"):
        function = fn(unit, name)
        assert any(
            e.get("kind") == "opaque_handle" and e.get("param") == 0
            for e in function["memory_evidence"]
        )
    for name in ("memset_wrapper", "memcpy_wrapper", "memmove_wrapper", "strchr_wrapper"):
        function = fn(unit, name)
        assert {"kind": "result_offset"} in function["memory_evidence"]
        registration = {
            "module": "env",
            "field": name,
            "mode": "normal",
            "function": function,
            "signature": "(*)i",
        }
        guest = {
            "params": copy.deepcopy(function["params"][1:]),
            "result": {"kind": "pointer", "size": 4, "pointee": {"kind": "void"}},
        }
        assert not any(f.get("path") == "result" for f in memory(registration, guest, {}, {})[0])
    for name in ("malloc_wrapper", "calloc_wrapper"):
        assert {"kind": "result_offset"} in fn(unit, name)["memory_evidence"]
    assert {"kind": "result_offset"} not in fn(unit, "realloc_wrapper")["memory_evidence"]


def test_offset_evidence_is_scoped_to_parameter_and_nested_member(tmp_path):
    facts = extract(
        tmp_path,
        BODY
        + """
union Payload { unsigned ptr; unsigned value; };
struct Message { union Payload first, second; };
int wrapper(wasm_exec_env_t env, struct Message *a, struct Message *b) {
    struct Message local = {0};
    wasm_runtime_addr_app_to_native(env, local.second.ptr);
    unsigned offset = a->first.ptr;
    return !!wasm_runtime_addr_app_to_native(env, offset) + b->first.value;
}
""",
    )
    native = {r["id"]: r for r in facts["records"]}
    root = next(r for r in native.values() if r["name"] == "Message")
    nested = next(r for r in native.values() if r["name"] == "Payload")
    guest = copy.deepcopy(native)
    guest[nested["id"]]["fields"][0]["type"] = {"kind": "pointer", "size": 4}
    wrapper = fn(facts, "wrapper")
    reg = {"function": wrapper, "signature": "(**)i"}
    declaration = {"params": copy.deepcopy(wrapper["params"][1:])}
    errors, _ = memory(reg, declaration, native, guest)
    assert {e["path"] for e in errors} == {
        "param[0].second.ptr",
        "param[1].first.ptr",
        "param[1].second.ptr",
    }
    assert any(
        e.get("offset_param") == 0
        and e.get("record") == root["id"]
        and e.get("offset_field") == "first.ptr"
        for e in wrapper["memory_evidence"]
    )


def test_offset_conversion_cannot_cover_an_unrelated_parameter(tmp_path):
    facts = extract(
        tmp_path,
        BODY
        + """
struct Message { unsigned ptr; };
int wrapper(wasm_exec_env_t env, struct Message *a, struct Message *b) {
    return !!wasm_runtime_addr_app_to_native(env, a->ptr) + !!b->ptr;
}
""",
    )
    native = {r["id"]: r for r in facts["records"]}
    guest = copy.deepcopy(native)
    root = next(r for r in guest.values() if r["name"] == "Message")
    root["fields"][0]["type"] = {"kind": "pointer", "size": 4}
    wrapper = fn(facts, "wrapper")
    reg = {"function": wrapper, "signature": "(**)i"}
    declaration = {"params": copy.deepcopy(wrapper["params"][1:])}
    errors, _ = memory(reg, declaration, native, guest)
    assert [e["path"] for e in errors] == ["param[1].ptr"]


@pytest.mark.parametrize(
    "body",
    [
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return p->value;",
        "Data *p=wasm_runtime_addr_app_to_native(env,offset); return p->value;",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); Data *q=p; return q->value;",
        "unsigned copy=offset; return ((Data *)wasm_runtime_addr_app_to_native(env,copy))->value;",
        "unsigned copy; copy=offset; return ((Data *)wasm_runtime_addr_app_to_native(env,copy))->value;",
        "return ((Data *)wasm_runtime_addr_app_to_native(env,(unsigned long long)offset))->value;",
        "return ((Data *)wasm_runtime_addr_app_to_native(env,offset))->value + ((Data *)wasm_runtime_addr_app_to_native(env,offset))->value;",
    ],
)
def test_raw_offset_requires_retained_typed_consumption(tmp_path, body):
    facts = extract(tmp_path, BODY + "int wrapper(void *env,unsigned offset) {" + body + "}")
    offsets = [e for e in fn(facts, "wrapper")["memory_evidence"] if e.get("kind") == "offset"]
    assert offsets and all(e["native_type"]["kind"] == "record" for e in offsets)


@pytest.mark.parametrize(
    "body",
    [
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return consume(p);",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return ((char *)p)[0];",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return ((Other *)p)->other;",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return 0;",
        "(Data *)wasm_runtime_addr_app_to_native(env,offset); return 0;",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return p != 0;",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return sizeof(*p);",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); p=0; return p->value;",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,(unsigned char)offset); return p->value;",
        "return ((Data *)wasm_runtime_addr_app_to_native(env,(unsigned _BitInt(17))offset))->value;",
        "unsigned char copy=offset; return ((Data *)wasm_runtime_addr_app_to_native(env,copy))->value;",
        "unsigned short copy=offset; return ((Data *)wasm_runtime_addr_app_to_native(env,copy))->value;",
        "volatile unsigned copy=offset; return ((Data *)wasm_runtime_addr_app_to_native(env,copy))->value;",
        "return ((Data *)wasm_runtime_addr_app_to_native(env,(unsigned)(float)offset))->value;",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset+1); return p->value;",
        "offset=1; return ((Data *)wasm_runtime_addr_app_to_native(env,offset))->value;",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return p->value+consume(wasm_runtime_addr_app_to_native(env,offset));",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return p->value+((Other *)wasm_runtime_addr_app_to_native(env,offset))->other;",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); wasm_runtime_addr_app_to_native(env,offset); return p->value;",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return p->value+((Data *)wasm_runtime_addr_app_to_native(env,(unsigned char)offset))->value;",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return p->value+consume(wasm_runtime_addr_app_to_native(env,offset+1));",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return consume(wasm_runtime_addr_app_to_native(env,offset));",
        "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); unsigned copy=0; copy=offset; return p->value+consume(wasm_runtime_addr_app_to_native(env,copy));",
        "Data *p=wasm_runtime_addr_app_to_native(env,offset); unsigned copy=0; copy+=offset; return p->value+consume(wasm_runtime_addr_app_to_native(env,copy));",
        "static unsigned saved; Data *p=wasm_runtime_addr_app_to_native(env,saved); saved=offset; return p->value;",
        "unsigned copy; if (offset) copy=offset; Data *p=wasm_runtime_addr_app_to_native(env,copy); return p->value;",
    ],
)
def test_raw_offset_erasure_or_unexplained_conversion_stays_unverified(tmp_path, body):
    facts = extract(
        tmp_path,
        BODY
        + "typedef struct {unsigned other;} Other; extern int consume(void *);"
        + "int wrapper(void *env,unsigned offset) {"
        + body
        + "}",
    )
    assert not any(e.get("kind") == "offset" for e in fn(facts, "wrapper")["memory_evidence"])


@pytest.mark.parametrize(
    "body",
    [
        "return !!wasm_runtime_addr_app_to_native(env, (unsigned char)p->ptr);",
        "return !!wasm_runtime_addr_app_to_native(env, (unsigned _BitInt(17))p->ptr);",
        "unsigned short off = p->ptr; return !!wasm_runtime_addr_app_to_native(env, off);",
        "unsigned off; if (p->ptr) off = p->ptr; return !!wasm_runtime_addr_app_to_native(env, off);",
        "return wasm_runtime_validate_app_addr(env, p->ptr, 1);",
        "p->ptr=0; return !!wasm_runtime_addr_app_to_native(env, p->ptr);",
        "p->ptr++; return !!wasm_runtime_addr_app_to_native(env, p->ptr);",
        "unsigned *alias=&p->ptr; *alias=1; return !!wasm_runtime_addr_app_to_native(env,p->ptr);",
        "wasm_runtime_validate_app_addr(env, p->ptr, 1); "
        "return !!wasm_runtime_addr_app_to_native(env, (unsigned char)p->ptr);",
        "wasm_runtime_addr_app_to_native(env, p->ptr); "
        "return !!wasm_runtime_addr_app_to_native(env, (unsigned char)p->ptr);",
    ],
)
def test_incomplete_embedded_offset_cannot_prove_conversion(tmp_path, body):
    facts = extract(
        tmp_path,
        BODY
        + """
extern int wasm_runtime_validate_app_addr(void *, unsigned, unsigned);
struct IO { unsigned ptr; };
int io(wasm_exec_env_t env, struct IO *p) { BODY }
""".replace("BODY", body),
    )
    wrapper = fn(facts, "io")
    native = {r["id"]: r for r in facts["records"]}
    guest = copy.deepcopy(native)
    root = next(r for r in guest.values() if r["name"] == "IO")
    root["fields"][0]["type"] = {"kind": "pointer", "size": 4}
    reg = {"function": wrapper, "signature": "(*)i"}
    declaration = {"params": copy.deepcopy(wrapper["params"][1:])}
    issues, _ = memory(reg, declaration, native, guest)
    assert any(f["status"] == "unverified" and f["path"] == "param[0].ptr" for f in issues)


def test_checked_full_width_embedded_offset_keeps_layout_coverage(tmp_path):
    facts = extract(
        tmp_path,
        BODY
        + """
extern int wasm_runtime_validate_app_addr(void *, unsigned, unsigned);
struct IO { unsigned ptr; };
int io(wasm_exec_env_t env, struct IO *p) {
    unsigned off = p->ptr;
    if (!wasm_runtime_validate_app_addr(env, off, 1))
        return -1;
    return !!wasm_runtime_addr_app_to_native(env, off);
}
""",
    )
    wrapper = fn(facts, "io")
    native = {r["id"]: r for r in facts["records"]}
    guest = copy.deepcopy(native)
    root = next(r for r in guest.values() if r["name"] == "IO")
    root["fields"][0]["type"] = {"kind": "pointer", "size": 4}
    reg = {"function": wrapper, "signature": "(*)i"}
    declaration = {"params": copy.deepcopy(wrapper["params"][1:])}
    issues, records = memory(reg, declaration, native, guest)
    assert not issues and len(records) == 1


@pytest.mark.parametrize(
    "expression,converted",
    [
        ("sizeof(CALL)", False),
        ("_Generic(1, int: 0, default: CALL)", False),
        ("__builtin_choose_expr(1, 0, CALL)", False),
        ("_Generic(1, int: CALL, default: 0)", True),
    ],
)
def test_unevaluated_address_translation_supplies_no_evidence(tmp_path, expression, converted):
    call = "wasm_runtime_addr_app_to_native(env, p->ptr)"
    facts = extract(
        tmp_path,
        BODY
        + """
struct IO { unsigned ptr; };
void wrap(wasm_exec_env_t env, struct IO *p) { (void)(EXPR); }
""".replace("EXPR", expression.replace("CALL", call)),
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(e.get("offset_use") == "conversion" for e in evidence) == converted


@pytest.mark.parametrize(
    "expression,active",
    [
        ("sizeof(offset = 0)", False),
        ("sizeof(++offset)", False),
        ("_Generic(1, int: 0, default: ++offset)", False),
        ("__builtin_choose_expr(1, ++offset, 0)", True),
    ],
)
def test_only_evaluated_writes_invalidate_offsets(tmp_path, expression, active):
    facts = extract(
        tmp_path,
        BODY
        + """
int wrap(wasm_exec_env_t env, unsigned offset) {
    (void)(EXPR);
    return ((Data *)wasm_runtime_addr_app_to_native(env, offset))->value;
}
""".replace("EXPR", expression),
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(e["kind"] == "offset" for e in evidence) == (not active)
