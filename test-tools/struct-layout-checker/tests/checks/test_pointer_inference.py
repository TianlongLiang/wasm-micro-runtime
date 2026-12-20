"""Infer pointer roles only from signatures or compiler body evidence."""

import copy

import pytest

from utils.compiler.layouts import roots

from ..ast_helpers import NATIVE_SYMBOLS, extract
from .helpers import BODY, fixture, fn, memory, pointer


@pytest.mark.parametrize("candidate_count", [0, 1, 2])
def test_unresolved_record_reports_only_unique_measured_difference(candidate_count):
    reg, guest, records = fixture()
    reg["function"]["params"][1]["pointee"] = {"kind": "void"}
    records = copy.deepcopy(records)
    records["host:1"]["size"] += 8
    reg["function"]["memory_evidence"] = [
        {
            "kind": "unresolved_cast",
            "param": 0,
            "native_type": {"kind": "record", "record": "host:1"},
        }
        for _ in range(candidate_count)
    ] or [{"kind": "unresolved_cast", "param": 0}]
    issues, _ = memory(reg, guest, records, fixture()[2])
    assert any(f["code"] == "MEMORY_ROLE" for f in issues)
    assert any(f["code"] == "LAYOUT" for f in issues) == (candidate_count > 0)


def test_buffer_inference_does_not_erase_typed_mismatch():
    reg, guest, records = fixture()
    reg["function"]["params"][1] = pointer({"kind": "void"})
    assert any(f["status"] == "unverified" for f in memory(reg, guest, records, records)[0])


def test_inferred_buffer_validates_length_type():
    reg, guest, records = fixture()
    reg["function"]["params"][1] = pointer({"kind": "void"})
    guest["params"][0] = pointer({"kind": "void"})
    guest["params"][1]["size"] = 8
    findings, _ = memory(reg, guest, records, records)
    assert any(f["code"] == "MEMORY_LENGTH" for f in findings)


def test_conflicting_body_observations_stay_unverified():
    reg, guest, records = fixture()
    reg["signature"] = "(*i)i"
    reg["function"]["params"][1] = pointer({"kind": "void"})
    guest["params"][0] = pointer({"kind": "void"})
    reg["function"]["memory_evidence"] = [
        {"param": 0, "kind": "buffer", "length_param": 1, "units": "bytes"},
        {"param": 0, "kind": "buffer", "length_param": 2, "units": "bytes"},
    ]
    assert any(f["code"] == "MEMORY_ROLE" for f in memory(reg, guest, records, records)[0])


ERASED_TYPES = """
typedef void *wasm_exec_env_t;
typedef struct { unsigned value; } Payload;
typedef struct { unsigned other; } Other;
extern int service(Payload *, unsigned);
"""


@pytest.mark.parametrize(
    "body",
    [
        "return service((Payload *)data, size);",
        "void *alias=data; return service((Payload *)alias,size);",
        "Payload *p=(Payload *)data; if (!data) return -1; return service(p,size);",
    ],
)
def test_one_record_cast_supplies_native_record(tmp_path, body):
    facts = extract(
        tmp_path,
        ERASED_TYPES + "int wrapper(wasm_exec_env_t env,void *data,unsigned size) {" + body + "}",
    )
    fn = next(f for f in facts["functions"] if f["name"] == "wrapper")
    evidence = [e for e in fn["memory_evidence"] if e.get("kind") == "record_cast"]
    assert len(evidence) == 1
    assert evidence[0]["native_type"]["kind"] == "record"
    assert evidence[0]["native_type"]["record"] in roots(fn, native=True, implementation=True)


@pytest.mark.parametrize(
    "body",
    [
        "return service((Payload *)((char *)data+4),size);",
        "return service((Payload *)(Other *)data,size);",
        "void *alias=data; alias=0; return service((Payload *)alias,size);",
        "void *alias=data; return ((unsigned *)alias)[0]+service((Payload *)alias,size);",
        "if ((Payload *)data) return ((unsigned *)data)[1]; return 0;",
        "Payload *p=(Payload *)data; return ((unsigned *)p)[0];",
        "Payload *p=(Payload *)data; p=(Payload *)0; return service(p,size);",
        "Payload *p=(Payload *)data; Other *q=(Other *)data; return p->value+q->other;",
        "Payload *p=(Payload *)data; return ((unsigned *)data)[0]+p->value;",
        "Payload *p=(Payload *)data; data=0; return service(p,size);",
    ],
)
def test_changed_or_ambiguous_record_cast_remains_unverified(tmp_path, body):
    facts = extract(
        tmp_path,
        ERASED_TYPES + "int wrapper(wasm_exec_env_t env,void *data,unsigned size) {" + body + "}",
    )
    fn = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in fn["memory_evidence"])


def test_inferred_private_record_compares_fields_and_warns():
    reg, guest, records = fixture()
    reg["function"]["params"][1]["pointee"] = {"kind": "void"}
    rec = records["host:1"]
    reg["function"]["memory_evidence"] = [
        {"kind": "record_cast", "param": 0, "native_type": {"kind": "record", "record": "host:1"}}
    ]
    native = copy.deepcopy(records)
    native["host:1"]["name"] = "Private"
    native["host:1"]["location"] = "native.c:3"
    rec["location"] = "shared.h:1"
    issues, checked = memory(reg, guest, native, records)
    assert [f["code"] for f in issues] == ["PRIVATE_RECORD_COPY"]
    assert checked
    native["host:1"]["fields"][0]["type"]["signed"] = True
    issues, _ = memory(reg, guest, native, records)
    assert any(f["code"] == "LAYOUT_SIGNEDNESS" for f in issues)


def test_byte_parameter_without_a_proven_cast_does_not_establish_a_record():
    reg, guest, records = fixture()
    reg["function"]["params"][1]["pointee"] = {"kind": "int", "size": 1}
    issues, checked = memory(reg, guest, records, records)
    assert not checked
    assert [(f["status"], f["code"]) for f in issues] == [("unverified", "MEMORY_ROLE")]


def test_raw_pointer_call_requires_resolved_validator(tmp_path):
    from utils.checks.bindings import providers

    source = (
        ERASED_TYPES
        + NATIVE_SYMBOLS
        + """
extern int check(void *, void *, unsigned);
int wrapper(wasm_exec_env_t env,void *data,unsigned size) {
 Payload *p=(Payload *)data;
 if (!check(env,data,size)) return -1;
 return service(p,size);
}
static NativeSymbol symbols[]={{"api",wrapper,"(*~)i",0}};
void install(void) {wasm_runtime_register_natives("env",symbols,1);}
"""
    )
    facts = extract(tmp_path, source)
    rows, issues = providers([facts], implementation=True)
    assert not issues
    assert not any(e.get("kind") == "record_cast" for e in rows[0]["function"]["memory_evidence"])
    facts = extract(
        tmp_path,
        source
        + """
extern int wasm_runtime_validate_native_addr(void *,void *,unsigned);
int check(void *env,void *p,unsigned n) {return wasm_runtime_validate_native_addr(env,p,n);}
""",
    )
    rows, issues = providers([facts], implementation=True)
    assert not issues
    assert any(e.get("kind") == "record_cast" for e in rows[0]["function"]["memory_evidence"])


@pytest.mark.parametrize(
    "statement",
    [
        "Payload *p=(Payload *)data; service(p,size); service((Payload *)((char *)data+4),size); return 0;",
        "Payload *p=(Payload *)data; service(p,size); return data != (void *)1;",
        "Payload *p=(Payload *)data; Payload **escaped=&p; return service(p,size);",
    ],
)
def test_unchecked_extra_use_does_not_supply_type(tmp_path, statement):
    facts = extract(
        tmp_path,
        ERASED_TYPES
        + "int wrapper(wasm_exec_env_t env,void *data,unsigned size) {"
        + statement
        + "}",
    )
    fn = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in fn["memory_evidence"])


@pytest.mark.parametrize(
    "body",
    [
        "return consume((Payload *)data);",
        "Payload *p=(Payload *)data; return consume(p);",
        "Payload *p=(Payload *)data; void *q=p; return consume(q);",
        "Payload *p=(Payload *)data; return ((char *)p)[0];",
        "Payload *p=(Payload *)data; return ((Other *)p)->other;",
        "Payload *p=(Payload *)data; unsigned long address=(unsigned long)p; return address;",
    ],
)
def test_record_cast_must_retain_pointee_type(tmp_path, body):
    facts = extract(
        tmp_path,
        ERASED_TYPES
        + "extern int consume(const void *);"
        + "int wrapper(void *env,void *data,unsigned size) {"
        + body
        + "}",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


@pytest.mark.parametrize("read", ["((Other *)p)->other", "((char *)p)[0]"])
def test_validating_helper_must_not_read_a_different_representation(tmp_path, read):
    from utils.checks.bindings import providers

    source = (
        ERASED_TYPES
        + NATIVE_SYMBOLS
        + """
extern int wasm_runtime_validate_native_addr(void *,void *,unsigned);
int check(void *env,void *p,unsigned n) {
 return wasm_runtime_validate_native_addr(env,p,n) && READ;
}
int wrapper(void *env,void *data,unsigned size) {
 Payload *p=(Payload *)data;
 if (!check(env,data,size)) return -1;
 return service(p,size);
}
static NativeSymbol symbols[]={{"api",wrapper,"(*~)i",0}};
void install(void) {wasm_runtime_register_natives("env",symbols,1);}
"""
    )
    rows, issues = providers([extract(tmp_path, source.replace("READ", read))], implementation=True)
    assert not issues
    assert not any(e.get("kind") == "record_cast" for e in rows[0]["function"]["memory_evidence"])


@pytest.mark.parametrize("suffix,private", [("3:9", False), ("3:8", True), ("4:9", True)])
def test_private_copy_compares_resolved_source_positions(tmp_path, suffix, private):
    reg, guest, records = fixture()
    reg["function"]["params"][1]["pointee"] = {"kind": "void"}
    reg["function"]["memory_evidence"] = [
        {"kind": "record_cast", "param": 0, "native_type": {"kind": "record", "record": "host:1"}}
    ]
    header = tmp_path / "shared.h"
    header.touch()
    alias = tmp_path / "include"
    alias.symlink_to(tmp_path, target_is_directory=True)
    records["host:1"]["location"] = f"{header}:3:9"
    native = copy.deepcopy(records)
    native["host:1"]["location"] = f"{alias}/../{tmp_path.name}/shared.h:{suffix}"
    issues, checked = memory(reg, guest, native, records)
    assert checked
    assert any(f["code"] == "PRIVATE_RECORD_COPY" for f in issues) is private
    native["host:1"]["fields"][0]["name"] = "other"
    issues, _ = memory(reg, guest, native, records)
    expected = ("unverified", "LAYOUT_PRIVATE_FIELD") if private else ("mismatch", "LAYOUT_FIELD")
    assert expected in [(f["status"], f["code"]) for f in issues]


@pytest.mark.parametrize(
    "body",
    [
        "Payload *p=data; return service(p,size);",
        "return service(data,size);",
        "const Payload *p=data; return p->value;",
    ],
)
def test_implicit_record_pointer_conversion_supplies_type(tmp_path, body):
    facts = extract(
        tmp_path, ERASED_TYPES + "int wrapper(void *env,void *data,unsigned size) {" + body + "}"
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert len([e for e in wrapper["memory_evidence"] if e.get("kind") == "record_cast"]) == 1


@pytest.mark.parametrize(
    "body",
    [
        "Payload *p=data; return consume(p);",
        "Payload *p=data; Other *q=data; return p->value+q->other;",
        "Payload *p=data; return ((char *)p)[0];",
        "Payload *p=data; p=0; return service(p,size);",
    ],
)
def test_implicit_conversion_still_requires_single_retained_type(tmp_path, body):
    facts = extract(
        tmp_path,
        ERASED_TYPES
        + "extern int consume(void *);"
        + "int wrapper(void *env,void *data,unsigned size) {"
        + body
        + "}",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


@pytest.mark.parametrize("cast", ["(short *)data", "data"])
def test_scalar_pointer_conversion_supplies_pointee(tmp_path, cast):
    facts = extract(
        tmp_path,
        "extern int service(short *); int wrapper(void *env,void *data) { return service("
        + cast
        + "); }",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    casts = [e for e in wrapper["memory_evidence"] if e.get("kind") == "record_cast"]
    assert len(casts) == 1
    assert casts[0]["native_type"]["kind"] == "int"
    assert casts[0]["native_type"]["size"] == 2


@pytest.mark.parametrize(
    "body",
    [
        "short *p=(short *)data; return consume(p);",
        "short *p=(short *)data; return ((unsigned short *)p)[0];",
        "short *p=(short *)data; return p[0]+((char *)data)[0];",
    ],
)
def test_scalar_cast_with_erased_or_different_use_stays_unverified(tmp_path, body):
    facts = extract(
        tmp_path, "extern int consume(void *); int wrapper(void *env,void *data) {" + body + "}"
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


@pytest.mark.parametrize(
    "change,code",
    [
        (dict(), None),
        (dict(signed=False), "LAYOUT_SIGNEDNESS"),
        (dict(size=4), "LAYOUT"),
        (dict(align=4), "LAYOUT_ALIGNMENT"),
    ],
)
def test_inferred_scalar_pointee_is_compared(change, code):
    typ = {"kind": "int", "size": 2, "align": 2, "signed": True}
    observed = dict(typ, **change)
    native = {
        "function": {
            "params": [{}, {"kind": "pointer", "pointee": {"kind": "void"}}],
            "memory_evidence": [{"kind": "record_cast", "param": 0, "native_type": observed}],
        },
        "signature": "(*)i",
    }
    guest = {"params": [{"kind": "pointer", "pointee": typ}]}
    issues, _ = memory(native, guest, {}, {})
    assert (not issues) if code is None else any(f["code"] == code for f in issues)


def test_inferred_scalar_uses_vendor_compiler_measurements(monkeypatch):
    from utils.compiler import ccac
    from utils.compiler.commands import Command

    typ = dict(kind="int", spelling="short", size=8, align=8, signed=False)
    fn = dict(
        params=[],
        result=dict(kind="void"),
        memory_evidence=[dict(kind="record_cast", param=0, native_type=typ)],
    )
    unit = {"_command": Command(compiler="ccac", source="demo.c", flags=[], cwd=".")}

    def measure(*args, undefines):
        assert not undefines
        expressions = args[-1]
        values = {
            "sizeof(void *)": 4,
            "sizeof(int)": 4,
            "sizeof(long)": 4,
            "sizeof(short)": 2,
            "_Alignof(short)": 2,
            "((short)-1 < (short)0)": 1,
        }
        return "little", [values[expr] for expr in expressions]

    monkeypatch.setattr(ccac, "measure", measure)
    ccac._measure_types(unit, [fn])
    assert (typ["size"], typ["align"], typ["signed"]) == (2, 2, True)


@pytest.mark.parametrize(
    "body,unused",
    [
        ("return 0;", True),
        ("(void)data; return 0;", False),
        ("return data != 0;", False),
        ("return ((char *)data)[0];", False),
        ("void *p=data; return 0;", False),
        ("return sizeof(data);", False),
        ("return sizeof(char[(unsigned long)data]);", False),
    ],
)
def test_unused_pointer_requires_no_compiled_reference(tmp_path, body, unused):
    facts = extract(tmp_path, "int wrapper(void *env,void *data) {" + body + "}")
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert any(e.get("kind") == "unused_pointer" for e in wrapper["memory_evidence"]) == unused


def test_unused_pointer_needs_no_layout_and_reports_the_reason():
    native = {
        "function": {
            "params": [{}, {"kind": "pointer", "pointee": {"kind": "void"}}],
            "memory_evidence": [{"kind": "unused_pointer", "param": 0}],
        },
        "signature": "(*)i",
    }
    guest = {"params": [{"kind": "pointer", "pointee": {"kind": "record", "record": "missing"}}]}
    issues, records = memory(native, guest, {}, {})
    assert not records
    assert [(f["status"], f["code"]) for f in issues] == [("verified", "UNUSED_POINTER")]
    assert "does not access" in issues[0]["message"]


@pytest.mark.parametrize(
    "body",
    [
        "return variadic(0,(Payload *)data);",
        "Payload *p=(Payload *)data; return consume(p+1);",
        "Payload *p=(Payload *)data; return consume(&*p);",
        "Payload *p=(Payload *)data; return consume(&p[0]);",
        "Payload *p=(Payload *)data; return sizeof(*p);",
        "Payload *p=(Payload *)data; return sizeof(p->value);",
        "Payload *p=(Payload *)data; return 0;",
        "(Payload *)data; return 0;",
        "Payload *p=(Payload *)data; return p != 0;",
        "Payload *p=(Payload *)data; return variadic(0,&p);",
        "Payload *p=(Payload *)data; consume(p+1); return p->value;",
        "Payload *p=(Payload *)data; Payload *q=p; return consume(q);",
    ],
)
def test_every_cast_use_requires_typed_consumption(tmp_path, body):
    facts = extract(
        tmp_path,
        ERASED_TYPES
        + "extern int consume(void *); extern int variadic(int,...);"
        + "int wrapper(void *env,void *data,unsigned size) {"
        + body
        + "}",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


@pytest.mark.parametrize(
    "body",
    [
        "Payload *p=(Payload *)data; Payload *q=p; return service(q,size);",
        "Payload *p=(Payload *)data; if (!p) return 0; return p->value;",
        "Payload *p=data; if (sizeof(*p) != size) return -1; return p->value;",
        "return service(((Payload *)data)+1,size);",
        "Payload *p=(Payload *)data; return p[0].value;",
    ],
)
def test_typed_consumption_retains_aliases_and_record_arithmetic(tmp_path, body):
    facts = extract(
        tmp_path, ERASED_TYPES + "int wrapper(void *env,void *data,unsigned size) {" + body + "}"
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


@pytest.mark.parametrize(
    "body",
    [
        "return ((struct Other *)data)->value;",
        "Data *alias = data; return ((struct Other *)alias)->value;",
        "void *alias = data; return ((struct Other *)alias)->value;",
        "void *a = data; void *b = a; return ((struct Other *)b)->value;",
        "void *a = 0; a = data; return ((struct Other *)a)->value;",
        "return ((struct Other *)&*data)->value;",
        "return ((struct Other *)&data[0])->value;",
        "return ((struct Other *)(data + 1))->value;",
    ],
)
def test_typed_pointer_reinterpretations_are_unverified(tmp_path, body):
    facts = extract(
        tmp_path,
        BODY
        + "struct Other { long long pad; unsigned value; };"
        + "int wrapper(wasm_exec_env_t env, Data *data) {"
        + body
        + "}",
    )
    evidence = fn(facts, "wrapper")["memory_evidence"]
    assert {"kind": "typed_reinterpretation", "param": 0} in evidence
    reg, guest, records = fixture()
    reg["function"]["memory_evidence"] = evidence
    issues, _ = memory(reg, guest, records, records)
    assert any(f["status"] == "unverified" and f["code"] == "MEMORY_ROLE" for f in issues)
    native_records = copy.deepcopy(records)
    native_records["host:1"]["size"] = 8
    issues, _ = memory(reg, guest, native_records, records)
    assert any(f["status"] == "mismatch" for f in issues)


@pytest.mark.parametrize(
    "body",
    [
        "return data->value;",
        "const Data *alias = data; return alias->value;",
        "return ((const Data *)data)->value;",
        "return wasm_runtime_validate_native_addr(env, data, sizeof(*data));",
        "Data copy; __builtin_memcpy(&copy, data, sizeof(copy)); return copy.value;",
        "return ((const unsigned char *)data)[0];",
        "return *(const int *)&data->value;",
        "return *(int *)wasm_runtime_addr_app_to_native(env, data->value);",
    ],
)
def test_typed_pointer_normal_uses_keep_their_contract(tmp_path, body):
    facts = extract(tmp_path, BODY + "int wrapper(wasm_exec_env_t env, Data *data) {" + body + "}")
    evidence = fn(facts, "wrapper")["memory_evidence"]
    assert not any(e.get("kind") == "typed_reinterpretation" for e in evidence)
    reg, guest, records = fixture()
    reg["function"]["memory_evidence"] = evidence
    issues, _ = memory(reg, guest, records, records)
    assert not issues


@pytest.mark.parametrize(
    "expression,active",
    [
        ("sizeof(((long long *)p)[0])", False),
        ("_Generic(1, int: 0, default: ((long long *)p)[0])", False),
        ("__builtin_choose_expr(1, ((long long *)p)[0], 0)", True),
    ],
)
def test_only_evaluated_casts_change_pointer_contracts(tmp_path, expression, active):
    facts = extract(
        tmp_path,
        BODY
        + """
int wrap(wasm_exec_env_t env, Data *p) {
    (void)(EXPR);
    return p->value;
}
""".replace("EXPR", expression),
    )
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(e["kind"] == "typed_reinterpretation" for e in evidence) == active


@pytest.mark.parametrize(
    "initializer",
    ["(Other){ .other = p->value }", "(Other){ p->value }", "(Other){ sizeof(p->value) }"],
)
def test_record_access_in_initializer_forms(tmp_path, initializer):
    facts = extract(
        tmp_path,
        ERASED_TYPES
        + "int wrapper(wasm_exec_env_t env, void *data) { Payload *p=data; Other out="
        + initializer
        + "; return out.other; }",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"]) == (
        "sizeof" not in initializer
    )


@pytest.mark.parametrize(
    "body,accepted",
    [
        ("Payload *p; if (!data || size != sizeof(*p)) return 0; p=data; return p->value;", True),
        ("Payload *p; p=data; p=0; return p->value;", False),
        ("Payload *p; if (size) p=data; return p->value;", False),
        ("Payload *p=data; memset(p,0,sizeof(*p)); return p->value;", True),
        ("Payload *p=data; __builtin_memset(p,0,sizeof(*p)); return p->value;", True),
        ("Payload *p=data; consume(p); return p->value;", False),
    ],
)
def test_local_assignment_and_byte_clear_keep_record_type(tmp_path, body, accepted):
    facts = extract(
        tmp_path,
        ERASED_TYPES
        + "extern void *memset(void *, int, __SIZE_TYPE__); extern void consume(void *);\n"
        + "int wrapper(wasm_exec_env_t env,void *data,unsigned size) {"
        + body
        + "}",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"]) == accepted


def test_user_defined_clear_does_not_supply_a_byte_write_model(tmp_path):
    facts = extract(
        tmp_path,
        ERASED_TYPES
        + "void *memset(void *p, int n, __SIZE_TYPE__ size) { return p; }\n"
        + "int wrapper(wasm_exec_env_t env, void *data) { Payload *p=data; memset(p,0,sizeof(*p)); return p->value; }",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


def test_lost_record_type_names_expression_location(tmp_path):
    facts = extract(
        tmp_path,
        ERASED_TYPES
        + "extern void consume(void *);\nint wrapper(wasm_exec_env_t env, void *data) { Payload *p=data; consume(p); return p->value; }",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    unresolved = next(e for e in wrapper["memory_evidence"] if e.get("kind") == "unresolved_cast")
    assert "fixture.c:" in unresolved["access_location"]


@pytest.mark.parametrize("arg", ["p", "(void *)p", "(unsigned long)p"])
@pytest.mark.parametrize("read", [True, False])
def test_logging_a_typed_alias_neither_proves_nor_invalidates_a_read(tmp_path, arg, read):
    body = "return p->value;" if read else "return 0;"
    source = ERASED_TYPES + f"""
extern void log_message(const char *, ...);
int wrapper(wasm_exec_env_t env, void *data) {{
    Payload *p = data;
    log_message("pointer %p", {arg});
    {body}
}}
"""
    wrapper = fn(extract(tmp_path, source), "wrapper")
    assert any(e["kind"] == "record_cast" for e in wrapper["memory_evidence"]) == read
