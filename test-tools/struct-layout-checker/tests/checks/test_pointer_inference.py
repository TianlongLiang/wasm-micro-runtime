"""Infer pointer roles only from signatures or compiler body evidence."""
import copy

import pytest

from utils.compiler.layouts import roots

from ..ast_helpers import extract
from .helpers import fixture, memory, pointer


BODY = '''
typedef void *wasm_exec_env_t;
extern int wasm_runtime_validate_native_addr(void *, void *, unsigned long long);
extern void *wasm_runtime_addr_app_to_native(void *, unsigned);
extern unsigned wasm_runtime_addr_native_to_app(void *, void *);
typedef struct Data { unsigned value; } Data;
'''


def fn(facts, name):
    return next(f for f in facts['functions'] if f['name'] == name)


def test_body_buffer_array_offset_and_handle(tmp_path):
    facts = extract(tmp_path, BODY + '''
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
''')
    for name, kind in [('bytes', 'buffer'), ('array', 'record_array'), ('offset', 'offset'),
                       ('handle', 'opaque_handle'), ('discarded', 'opaque_handle')]:
        evidence = fn(facts, name)['memory_evidence']
        assert evidence[0]['kind'] == kind
        assert evidence[0]['param'] == 0
    assert fn(facts, 'bytes')['memory_evidence'][0]['length_param'] == 1
    assert len(fn(facts, 'bytes')['memory_evidence']) == 1
    assert fn(facts, 'array')['memory_evidence'][0]['count_param'] == 1
    assert fn(facts, 'offset')['memory_evidence'][0]['native_type']['kind'] == 'record'
    for name in ('read_handle', 'aliased_handle'):
        assert fn(facts, name)['memory_evidence'] == [{"param": 0, "kind": "unresolved_cast"}]


def test_offset_fields_require_address_translation(tmp_path):
    facts = extract(tmp_path, BODY + '''
struct IO { unsigned buf_offset; unsigned len; };
int io(wasm_exec_env_t env, struct IO *p) {
    unsigned offset = p->buf_offset;
    return !!wasm_runtime_addr_app_to_native(env, offset);
}
''')
    evidence = fn(facts, 'io')['memory_evidence']
    assert evidence[0]['offset_field'] == 'buf_offset'
    assert evidence[0]['record'].endswith(':IO')


def test_buffer_inference_does_not_erase_typed_mismatch():
    reg, guest, records = fixture()
    reg['function']['params'][1] = pointer({'kind': 'void'})
    assert any(f['status'] == 'unverified'
               for f in memory(reg, guest, records, records)[0])


def test_inferred_buffer_validates_length_type():
    reg, guest, records = fixture()
    reg['function']['params'][1] = pointer({'kind': 'void'})
    guest['params'][0] = pointer({'kind': 'void'})
    guest['params'][1]['size'] = 8
    findings, _ = memory(reg, guest, records, records)
    assert any(f['code'] == 'MEMORY_LENGTH' for f in findings)


def test_conflicting_body_observations_stay_unverified():
    reg, guest, records = fixture()
    reg['signature'] = '(*i)i'
    reg['function']['params'][1] = pointer({'kind': 'void'})
    guest['params'][0] = pointer({'kind': 'void'})
    reg['function']['memory_evidence'] = [
        {'param': 0, 'kind': 'buffer', 'length_param': 1, 'units': 'bytes'},
        {'param': 0, 'kind': 'buffer', 'length_param': 2, 'units': 'bytes'}]
    assert any(f['code'] == 'MEMORY_ROLE' for f in memory(reg, guest, records, records)[0])


def test_field_order_and_width_alone_do_not_infer_offsets():
    reg, guest, records = fixture()
    native = copy.deepcopy(records)
    gr = copy.deepcopy(records)
    native['host:1']['fields'][0]['name'] = 'buf_offset'
    gr['host:1']['fields'][0] = {'name': 'buf', 'offset': 0,
                               'type': {'kind': 'pointer', 'size': 4}}
    assert memory(reg, guest, native, gr)[0]
    reg['function']['memory_evidence'] = [
        {'record': 'host:1', 'offset_param': 0, 'offset_field': 'buf_offset',
         'offset_use': 'conversion'}
    ]
    assert memory(reg, guest, native, gr)[0] == []


def test_body_offset_cast_compares_the_observed_record():
    reg, guest, records = fixture()
    reg['signature'] = '(ii)i'
    reg['function']['params'][1] = {'kind': 'int', 'size': 4, 'signed': False}
    reg['function']['memory_evidence'] = [
        {'param': 0, 'kind': 'offset',
         'native_type': {'kind': 'record', 'record': 'host:1', 'size': 4}}]
    assert memory(reg, guest, records, records)[0] == []
    changed = copy.deepcopy(records)
    changed['host:1']['fields'][0]['type']['size'] = 8
    assert any(f['status'] == 'mismatch'
               for f in memory(reg, guest, changed, records)[0])


def test_address_checks_do_not_turn_handles_into_memory_reads(tmp_path):
    facts = extract(tmp_path, BODY + '''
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
''')
    for name in ('checked_handle', 'null_checked'):
        assert any(e.get('kind') == 'opaque_handle' for e in fn(facts, name)['memory_evidence'])
    assert not any(e.get('kind') == 'opaque_handle'
                   for e in fn(facts, 'checked_read')['memory_evidence'])


def test_returned_offsets_require_every_return_to_be_converted_or_zero(tmp_path):
    facts = extract(tmp_path, BODY + '''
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
''')
    for name in ('valid', 'conditional'):
        assert {'kind': 'result_offset'} in fn(facts, name)['memory_evidence']
    for name in ('mixed', 'changed', 'escaped', 'truncated', 'arbitrary'):
        assert {'kind': 'result_offset'} not in fn(facts, name)['memory_evidence']


def test_pointer_result_requires_four_byte_conversion_and_byte_pointee():
    reg, guest, records = fixture()
    guest['result'] = {'kind': 'pointer', 'size': 4, 'pointee': {'kind': 'void'}}
    reg['function']['result'] = {'kind': 'int', 'size': 4}
    assert any(f.get('path') == 'result' for f in memory(reg, guest, records, records)[0])
    reg['function']['memory_evidence'] = [{'kind': 'result_offset'}]
    assert memory(reg, guest, records, records)[0] == []
    reg['function']['result']['size'] = 8
    assert any(f.get('path') == 'result' for f in memory(reg, guest, records, records)[0])
    reg['function']['result']['size'] = 4
    guest['result']['pointee'] = {'kind': 'record', 'record': 'host:1'}
    assert any(f.get('path') == 'result' for f in memory(reg, guest, records, records)[0])


def test_real_builtin_address_handles_and_returns(linux_wrappers):
    unit = linux_wrappers["libc_builtin_wrapper.c"]
    for name in ('free_wrapper', 'realloc_wrapper'):
        function = fn(unit, name)
        assert any(e.get('kind') == 'opaque_handle' and e.get('param') == 0
                   for e in function['memory_evidence'])
    for name in ('memset_wrapper', 'memcpy_wrapper', 'memmove_wrapper', 'strchr_wrapper'):
        function = fn(unit, name)
        assert {'kind': 'result_offset'} in function['memory_evidence']
        registration = {'module': 'env', 'field': name, 'mode': 'normal',
                        'function': function, 'signature': '(*)i'}
        guest = {'params': copy.deepcopy(function['params'][1:]),
                 'result': {'kind': 'pointer', 'size': 4, 'pointee': {'kind': 'void'}}}
        assert not any(f.get('path') == 'result'
                       for f in memory(registration, guest, {}, {})[0])
    for name in ('malloc_wrapper', 'calloc_wrapper'):
        assert {'kind': 'result_offset'} in fn(unit, name)['memory_evidence']
    assert {'kind': 'result_offset'} not in fn(unit, 'realloc_wrapper')['memory_evidence']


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
        tmp_path, ERASED_TYPES + "int wrapper(wasm_exec_env_t env,void *data,unsigned size) {" + body + "}"
    )
    fn = next(f for f in facts["functions"] if f["name"] == "wrapper")
    evidence = [e for e in fn["memory_evidence"] if e.get("kind") == "record_cast"]
    assert len(evidence) == 1
    assert evidence[0]["native_type"]["kind"] == "record"
    assert evidence[0]["native_type"]["record"] in roots(fn, native=True)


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
        tmp_path, ERASED_TYPES + "int wrapper(wasm_exec_env_t env,void *data,unsigned size) {" + body + "}"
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
        + """
typedef struct NativeSymbol {const char *symbol;void *func_ptr;const char *signature;void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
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
    rows, issues = providers([facts])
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
    rows, issues = providers([facts])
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
        ERASED_TYPES + "int wrapper(wasm_exec_env_t env,void *data,unsigned size) {" + statement + "}",
    )
    fn = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in fn["memory_evidence"])


def test_sizeof_length_facade_retains_the_record_parameter(tmp_path):
    facts = extract(
        tmp_path,
        """
typedef struct {unsigned value;} Payload;
__attribute__((import_module("sensor"),import_name("read"))) int raw(int,unsigned);
static inline int read(Payload *p) {return raw((int)p,(unsigned)sizeof(*p));}
int run(void) {Payload p; return read(&p);}
""",
        mode="guest",
        flags=("--target=wasm32",),
    )
    fn = next(f for f in facts["functions"] if f["name"] == "read")
    assert fn.get("forwarding_import", {}).get("field") == "read"
    assert len(fn["params"]) == 2
    assert fn["params"][0]["pointee"]["kind"] == "record"


@pytest.mark.parametrize(
    "extra", ["sizeof(unsigned)", "sizeof(*p)+1", "4", "(unsigned short)sizeof(*p)"]
)
def test_unproven_length_is_not_a_facade(tmp_path, extra):
    facts = extract(
        tmp_path,
        """
typedef struct {unsigned a,b;} Payload;
__attribute__((import_module("sensor"),import_name("read"))) int raw(int,unsigned);
static inline int read(Payload *p) {return raw((int)p,EXTRA);}
int run(void) {Payload p; return read(&p);}
""".replace("EXTRA", extra),
        mode="guest",
        flags=("--target=wasm32",),
    )
    fn = next(f for f in facts["functions"] if f["name"] == "read")
    assert "forwarding_import" not in fn


@pytest.mark.parametrize("body", [
    "return consume((Payload *)data);",
    "Payload *p=(Payload *)data; return consume(p);",
    "Payload *p=(Payload *)data; void *q=p; return consume(q);",
    "Payload *p=(Payload *)data; return ((char *)p)[0];",
    "Payload *p=(Payload *)data; return ((Other *)p)->other;",
    "Payload *p=(Payload *)data; unsigned long address=(unsigned long)p; return address;",
])
def test_record_cast_must_retain_pointee_type(tmp_path, body):
    facts = extract(tmp_path, ERASED_TYPES + "extern int consume(const void *);"
                    + "int wrapper(void *env,void *data,unsigned size) {" + body + "}")
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


@pytest.mark.parametrize("read", ["((Other *)p)->other", "((char *)p)[0]"])
def test_validating_helper_must_not_read_a_different_representation(tmp_path, read):
    from utils.checks.bindings import providers
    source = ERASED_TYPES + """
typedef struct NativeSymbol {const char *symbol;void *func_ptr;const char *signature;void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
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
    rows, issues = providers([extract(tmp_path, source.replace("READ", read))])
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


@pytest.mark.parametrize("body", [
    "Payload *p=data; return service(p,size);",
    "return service(data,size);",
    "const Payload *p=data; return p->value;",
])
def test_implicit_record_pointer_conversion_supplies_type(tmp_path, body):
    facts = extract(tmp_path, ERASED_TYPES + "int wrapper(void *env,void *data,unsigned size) {" + body + "}")
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert len([e for e in wrapper["memory_evidence"] if e.get("kind") == "record_cast"]) == 1


@pytest.mark.parametrize("body", [
    "Payload *p=data; return consume(p);",
    "Payload *p=data; Other *q=data; return p->value+q->other;",
    "Payload *p=data; return ((char *)p)[0];",
    "Payload *p=data; p=0; return service(p,size);",
])
def test_implicit_conversion_still_requires_single_retained_type(tmp_path, body):
    facts = extract(tmp_path, ERASED_TYPES + "extern int consume(void *);"
                    + "int wrapper(void *env,void *data,unsigned size) {" + body + "}")
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


@pytest.mark.parametrize("cast", ["(short *)data", "data"])
def test_scalar_pointer_conversion_supplies_pointee(tmp_path, cast):
    facts = extract(tmp_path, "extern int service(short *); int wrapper(void *env,void *data) { return service("+cast+"); }")
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    casts = [e for e in wrapper["memory_evidence"] if e.get("kind") == "record_cast"]
    assert len(casts) == 1
    assert casts[0]["native_type"]["kind"] == "int"
    assert casts[0]["native_type"]["size"] == 2


@pytest.mark.parametrize("body", [
    "short *p=(short *)data; return consume(p);",
    "short *p=(short *)data; return ((unsigned short *)p)[0];",
    "short *p=(short *)data; return p[0]+((char *)data)[0];",
])
def test_scalar_cast_with_erased_or_different_use_stays_unverified(tmp_path, body):
    facts = extract(tmp_path, "extern int consume(void *); int wrapper(void *env,void *data) {"+body+"}")
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


@pytest.mark.parametrize("change,code", [(dict(),None), (dict(signed=False),"LAYOUT_SIGNEDNESS"),
                                         (dict(size=4),"LAYOUT"), (dict(align=4),"LAYOUT_ALIGNMENT")])
def test_inferred_scalar_pointee_is_compared(change, code):
    typ = {"kind":"int","size":2,"align":2,"signed":True}
    observed = dict(typ, **change)
    native = {"function":{"params":[{}, {"kind":"pointer","pointee":{"kind":"void"}}],
                          "memory_evidence":[{"kind":"record_cast","param":0,"native_type":observed}]},
              "signature":"(*)i"}
    guest = {"params":[{"kind":"pointer","pointee":typ}]}
    issues, _ = memory(native,guest,{}, {})
    assert (not issues) if code is None else any(f["code"] == code for f in issues)



def test_inferred_scalar_uses_vendor_compiler_measurements(monkeypatch):
    from utils.compiler import ccac
    from utils.compiler.commands import Command
    typ = dict(kind="int", spelling="short",size=8,align=8,signed=False)
    fn = dict(params=[], result=dict(kind="void"),
              memory_evidence=[dict(kind="record_cast",param=0,native_type=typ)])
    unit = {"_command": Command(compiler="ccac", source="demo.c", flags=[], cwd=".")}
    def measure(*args, undefines):
        assert not undefines
        expressions = args[-1]
        values = {"sizeof(void *)":4,"sizeof(int)":4,"sizeof(long)":4,
                  "sizeof(short)":2,"_Alignof(short)":2,"((short)-1 < (short)0)":1}
        return "little", [values[expr] for expr in expressions]
    monkeypatch.setattr(ccac,"measure",measure)
    ccac._measure_types(unit,[fn])
    assert (typ["size"],typ["align"],typ["signed"]) == (2,2,True)


@pytest.mark.parametrize("body,unused", [("return 0;",True), ("(void)data; return 0;",False),
    ("return data != 0;",False), ("return ((char *)data)[0];",False),
    ("void *p=data; return 0;",False), ("return sizeof(data);",False),
    ("return sizeof(char[(unsigned long)data]);",False)])
def test_unused_pointer_requires_no_compiled_reference(tmp_path, body, unused):
    facts = extract(tmp_path, "int wrapper(void *env,void *data) {"+body+"}")
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert any(e.get("kind") == "unused_pointer" for e in wrapper["memory_evidence"]) == unused


def test_unused_pointer_needs_no_layout_and_reports_the_reason():
    native = {"function":{"params":[{}, {"kind":"pointer","pointee":{"kind":"void"}}],
                          "memory_evidence":[{"kind":"unused_pointer","param":0}]},
              "signature":"(*)i"}
    guest = {"params":[{"kind":"pointer","pointee":{"kind":"record","record":"missing"}}]}
    issues, records = memory(native,guest,{}, {})
    assert not records
    assert [(f["status"],f["code"]) for f in issues] == [("verified","UNUSED_POINTER")]
    assert "does not access" in issues[0]["message"]



def test_unused_pointer_note_survives_json_and_text_report(monkeypatch, capsys):
    import utils.audit as audit
    from utils.report import render
    monkeypatch.setattr(audit, "check_lowering", lambda *args: [])
    monkeypatch.setattr(audit, "check_wrapper", lambda *args: [])
    row = {"function":{"name":"wrapper", "params":[{}, {"kind":"pointer","pointee":{"kind":"void"}}],
                       "memory_evidence":[{"kind":"unused_pointer","param":0}]},
           "unit":{}, "signature":"(*)i", "mode":"normal"}
    guest = {"params":[{"kind":"pointer","pointee":{"kind":"record","record":"missing"}}]}
    imp = {"module":"port", "field":"read", "status":"verified"}
    assert audit._check_import(imp,row,(guest,{}),True) == []
    assert "does not access" in imp["notes"][0]["message"]
    render({"imports":[imp],"findings":[],"exit_code":0,"coverage":{}}, "text")
    assert "does not access" in capsys.readouterr().out


@pytest.mark.parametrize("pointee", ["unsigned", "float", "unsigned [4]"])
def test_sizeof_length_facade_accepts_complete_scalar_and_array_objects(tmp_path, pointee):
    declaration = ("typedef " + pointee + " Value;" if "[" not in pointee else
                   "typedef unsigned Value[4];")
    facts = extract(tmp_path, declaration + """
__attribute__((import_module("port"), import_name("read")))
extern int raw(int ptr, int size);
static inline int read_value(const Value *p) {
    return raw((int)p, (int)sizeof(*p));
}
int run(void) { Value value = {0}; return read_value(&value); }
""", mode="guest", flags=("--target=wasm32",))
    fn = next(f for f in facts["functions"] if f["name"] == "read_value")
    assert fn.get("forwarding_import", {}).get("field") == "read"
    assert len(fn["params"]) == 2


@pytest.mark.parametrize("pointee", ["void", "struct Incomplete"])
def test_sizeof_length_facade_rejects_incomplete_object_types(tmp_path, pointee):
    facts = extract(tmp_path, """
struct Incomplete;
__attribute__((import_module("port"), import_name("read")))
extern int raw(int ptr, int size);
static inline int read_value(POINTEE *p) {
    return raw((int)p, sizeof(unsigned));
}
""".replace("POINTEE", pointee), mode="guest", flags=("--target=wasm32",))
    fn = next(f for f in facts["functions"] if f["name"] == "read_value")
    assert "forwarding_import" not in fn


@pytest.mark.parametrize("body", [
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
])
def test_every_cast_use_requires_typed_consumption(tmp_path, body):
    facts = extract(tmp_path, ERASED_TYPES + "extern int consume(void *); extern int variadic(int,...);"
                    + "int wrapper(void *env,void *data,unsigned size) {" + body + "}")
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert not any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


@pytest.mark.parametrize("body", [
    "Payload *p=(Payload *)data; Payload *q=p; return service(q,size);",
    "Payload *p=(Payload *)data; if (!p) return 0; return p->value;",
    "Payload *p=data; if (sizeof(*p) != size) return -1; return p->value;",
    "return service(((Payload *)data)+1,size);",
    "Payload *p=(Payload *)data; return p[0].value;",
])
def test_typed_consumption_retains_aliases_and_record_arithmetic(tmp_path, body):
    facts = extract(tmp_path, ERASED_TYPES + "int wrapper(void *env,void *data,unsigned size) {" + body + "}")
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrapper")
    assert any(e.get("kind") == "record_cast" for e in wrapper["memory_evidence"])


def test_offset_evidence_is_scoped_to_parameter_and_nested_member(tmp_path):
    facts = extract(tmp_path, BODY + """
union Payload { unsigned ptr; unsigned value; };
struct Message { union Payload first, second; };
int wrapper(wasm_exec_env_t env, struct Message *a, struct Message *b) {
    struct Message local = {0};
    wasm_runtime_addr_app_to_native(env, local.second.ptr);
    unsigned offset = a->first.ptr;
    return !!wasm_runtime_addr_app_to_native(env, offset) + b->first.value;
}
""")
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
        "param[0].second.ptr", "param[1].first.ptr", "param[1].second.ptr"
    }
    assert any(e.get("offset_param") == 0 and e.get("record") == root["id"]
               and e.get("offset_field") == "first.ptr" for e in wrapper["memory_evidence"])


def test_offset_conversion_cannot_cover_an_unrelated_parameter(tmp_path):
    facts = extract(tmp_path, BODY + """
struct Message { unsigned ptr; };
int wrapper(wasm_exec_env_t env, struct Message *a, struct Message *b) {
    return !!wasm_runtime_addr_app_to_native(env, a->ptr) + !!b->ptr;
}
""")
    native = {r["id"]: r for r in facts["records"]}
    guest = copy.deepcopy(native)
    root = next(r for r in guest.values() if r["name"] == "Message")
    root["fields"][0]["type"] = {"kind": "pointer", "size": 4}
    wrapper = fn(facts, "wrapper")
    reg = {"function": wrapper, "signature": "(**)i"}
    declaration = {"params": copy.deepcopy(wrapper["params"][1:])}
    errors, _ = memory(reg, declaration, native, guest)
    assert [e["path"] for e in errors] == ["param[1].ptr"]


@pytest.mark.parametrize("body", [
    "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); return p->value;",
    "Data *p=wasm_runtime_addr_app_to_native(env,offset); return p->value;",
    "Data *p=(Data *)wasm_runtime_addr_app_to_native(env,offset); Data *q=p; return q->value;",
    "unsigned copy=offset; return ((Data *)wasm_runtime_addr_app_to_native(env,copy))->value;",
    "unsigned copy; copy=offset; return ((Data *)wasm_runtime_addr_app_to_native(env,copy))->value;",
    "return ((Data *)wasm_runtime_addr_app_to_native(env,(unsigned long long)offset))->value;",
    "return ((Data *)wasm_runtime_addr_app_to_native(env,offset))->value + ((Data *)wasm_runtime_addr_app_to_native(env,offset))->value;",
])
def test_raw_offset_requires_retained_typed_consumption(tmp_path, body):
    facts = extract(tmp_path, BODY + "int wrapper(void *env,unsigned offset) {"+body+"}")
    offsets = [e for e in fn(facts, "wrapper")["memory_evidence"] if e.get("kind") == "offset"]
    assert offsets and all(e["native_type"]["kind"] == "record" for e in offsets)


@pytest.mark.parametrize("body", [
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
])
def test_raw_offset_erasure_or_unexplained_conversion_stays_unverified(tmp_path, body):
    facts = extract(tmp_path, BODY + "typedef struct {unsigned other;} Other; extern int consume(void *);"
                    + "int wrapper(void *env,unsigned offset) {"+body+"}")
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


@pytest.mark.parametrize("helper_type,unverified", [("Other", True), ("Data", False)])
@pytest.mark.parametrize("separate", [False, True, "changed-layout"])
@pytest.mark.parametrize("with_env", [False, True])
def test_typed_pointer_casts_in_one_level_helpers(
    tmp_path, helper_type, unverified, separate, with_env
):
    from utils.checks.bindings import providers

    common = (
        BODY
        + """
struct Other { long long pad; unsigned value; };
typedef struct NativeSymbol {const char *symbol;void *func_ptr;const char *signature;void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
"""
    )
    helper = (
        "int helper(wasm_exec_env_t env, void *p) { return (("
        + ("struct Other" if helper_type == "Other" else "Data")
        + " *)p)->value; }"
    )
    wrapper = """
extern int helper(wasm_exec_env_t, void *);
int wrapper(wasm_exec_env_t env, Data *data) { return helper(env,data); }
static NativeSymbol symbols[]={{"api",wrapper,"(*)i",0}};
void install(void) {wasm_runtime_register_natives("env",symbols,1);}
"""
    if not with_env:
        helper = helper.replace("helper(wasm_exec_env_t env, ", "helper(")
        wrapper = wrapper.replace("helper(wasm_exec_env_t, ", "helper(").replace(
            "helper(env,", "helper("
        )
    if separate:
        header = tmp_path / "shared.h"
        header.write_text(common.replace("unsigned value;", "VALUE_TYPE value;"))
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir()
        b.mkdir()
        helper_type_flag = "long long" if separate == "changed-layout" else "unsigned"
        units = [
            extract(
                a, '#include "../shared.h"\n' + helper, flags=("-DVALUE_TYPE=" + helper_type_flag,)
            ),
            extract(b, '#include "../shared.h"\n' + wrapper, flags=("-DVALUE_TYPE=unsigned",)),
        ]
        unverified |= separate == "changed-layout"
    else:
        units = [extract(tmp_path, common + helper + wrapper)]
    rows, issues = providers(units)
    assert not issues
    evidence = rows[0]["function"]["memory_evidence"]
    assert any(e.get("kind") == "typed_reinterpretation" for e in evidence) == unverified


@pytest.mark.parametrize("declared", ["char", "void"])
def test_erased_helper_read_cannot_hide_behind_byte_count(tmp_path, declared):
    from utils.checks.bindings import providers
    from .helpers import scalar

    text = (
        BODY
        + """
typedef struct NativeSymbol { const char *symbol; void *func_ptr;
    const char *signature; void *attachment; } NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static int read_word(void *p) { return *(int *)p; }
int wrapper(wasm_exec_env_t env, TYPE *p, unsigned n) { return read_word(p); }
static NativeSymbol table[] = {{"api", wrapper, "(*~)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""".replace("TYPE", declared)
    )
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors
    guest = {"params": [pointer(dict(scalar(), size=1, align=1)), scalar()]}
    findings, _ = memory(rows[0], guest, {}, {})
    assert any(f["status"] == "unverified" and f["code"] == "MEMORY_ROLE" for f in findings)


@pytest.mark.parametrize("separate", [False, True])
@pytest.mark.parametrize("parameter", ["Data", "void"])
@pytest.mark.parametrize("read_as", ["Data", "struct Other"])
def test_typed_access_in_deeper_helpers(tmp_path, separate, parameter, read_as):
    from utils.checks.bindings import providers

    header = tmp_path / "shared.h"
    header.write_text(
        BODY
        + """
struct Other { long long pad; unsigned value; };
typedef struct NativeSymbol {const char *symbol;void *func_ptr;
    const char *signature;void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
"""
        + f"int wasm_runtime_demo({parameter} *p);"
    )
    helper = f"int wasm_runtime_demo({parameter} *p) {{ return (({read_as} *)p)->value; }}"
    caller = f"""
static int middle({parameter} *p) {{ return wasm_runtime_demo(p); }}
static int forward(Data *a, Data *b) {{ return a->value + middle(b); }}
int wrap(wasm_exec_env_t env, Data *first, Data *second) {{ return forward(second, first); }}
static NativeSymbol table[] = {{{{"api", wrap, "(**)i", 0}}}};
void install(void) {{ wasm_runtime_register_natives("env", table, 1); }}
"""
    if separate:
        subdir = tmp_path / "subdir"
        subdir.mkdir()
        units = [
            extract(subdir, '#include "../shared.h"\n' + helper),
            extract(tmp_path, '#include "shared.h"\n' + caller),
        ]
    else:
        units = [extract(tmp_path, '#include "shared.h"\n' + helper + caller)]
    rows, issues = providers(units)
    assert not issues
    observed = rows[0]["function"]["memory_evidence"]
    changed = [e["param"] for e in observed if e["kind"] == "typed_reinterpretation"]
    assert changed == ([0] if read_as == "struct Other" else [])


@pytest.mark.parametrize("read_as", ["Data", "struct Other"])
def test_recursive_helpers_revisit_only_new_parameter_bindings(tmp_path, read_as):
    from utils.checks.bindings import providers

    unit = extract(
        tmp_path,
        BODY
        + """
struct Other { long long pad; unsigned value; };
typedef struct NativeSymbol {const char *symbol;void *func_ptr;
    const char *signature;void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
static int walk(void *a, void *b, unsigned depth) {
    if (depth) return walk(b, a, depth - 1);
    return ((READ_AS *)a)->value;
}
static int wrap(wasm_exec_env_t env, Data *p, Data *q, unsigned n) { return walk(p, q, n); }
static NativeSymbol table[] = {{"api", wrap, "(**i)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""".replace("READ_AS", read_as),
    )
    rows, issues = providers([unit])
    assert not issues
    observed = rows[0]["function"]["memory_evidence"]
    changed = sorted(e["param"] for e in observed if e["kind"] == "typed_reinterpretation")
    assert changed == ([0, 1] if read_as == "struct Other" else [])


@pytest.mark.parametrize("element", ["unsigned", "long long"])
def test_helper_definition_can_use_a_different_record_layout_without_a_cast(tmp_path, element):
    from utils.checks.bindings import providers

    (tmp_path / "shared.h").write_text("""
typedef struct Data { ELEMENT value; } Data;
int read_data(Data *p);
""")
    subdir = tmp_path / "reader"
    subdir.mkdir()
    reader = extract(
        subdir,
        '#include "../shared.h"\nint read_data(Data *p) { return p->value; }',
        flags=("-DELEMENT=" + element,),
    )
    caller = extract(
        tmp_path,
        """
#include "shared.h"
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {const char *symbol;void *func_ptr;
    const char *signature;void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
static int middle(Data *p) { return read_data(p); }
static int wrap(wasm_exec_env_t env, Data *p) { return middle(p); }
static NativeSymbol table[] = {{"api", wrap, "(*)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""",
        flags=("-DELEMENT=unsigned",),
    )
    rows, issues = providers([caller, reader])
    assert not issues
    observed = rows[0]["function"]["memory_evidence"]
    assert ({"kind": "typed_reinterpretation", "param": 0} in observed) == (element != "unsigned")


@pytest.mark.parametrize("expression,converted", [
    ("sizeof(CALL)", False),
    ("_Generic(1, int: 0, default: CALL)", False),
    ("__builtin_choose_expr(1, 0, CALL)", False),
    ("_Generic(1, int: CALL, default: 0)", True),
])
def test_unevaluated_address_translation_supplies_no_evidence(tmp_path, expression, converted):
    call = "wasm_runtime_addr_app_to_native(env, p->ptr)"
    facts = extract(tmp_path, BODY + """
struct IO { unsigned ptr; };
void wrap(wasm_exec_env_t env, struct IO *p) { (void)(EXPR); }
""".replace("EXPR", expression.replace("CALL", call)))
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(e.get("offset_use") == "conversion" for e in evidence) == converted


@pytest.mark.parametrize("expression,active", [
    ("sizeof(offset = 0)", False),
    ("sizeof(++offset)", False),
    ("_Generic(1, int: 0, default: ++offset)", False),
    ("__builtin_choose_expr(1, ++offset, 0)", True),
])
def test_only_evaluated_writes_invalidate_offsets(tmp_path, expression, active):
    facts = extract(tmp_path, BODY + """
int wrap(wasm_exec_env_t env, unsigned offset) {
    (void)(EXPR);
    return ((Data *)wasm_runtime_addr_app_to_native(env, offset))->value;
}
""".replace("EXPR", expression))
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(e["kind"] == "offset" for e in evidence) == (not active)


@pytest.mark.parametrize("expression,active", [
    ("sizeof(((long long *)p)[0])", False),
    ("_Generic(1, int: 0, default: ((long long *)p)[0])", False),
    ("__builtin_choose_expr(1, ((long long *)p)[0], 0)", True),
])
def test_only_evaluated_casts_change_pointer_contracts(tmp_path, expression, active):
    facts = extract(tmp_path, BODY + """
int wrap(wasm_exec_env_t env, Data *p) {
    (void)(EXPR);
    return p->value;
}
""".replace("EXPR", expression))
    evidence = fn(facts, "wrap")["memory_evidence"]
    assert any(e["kind"] == "typed_reinterpretation" for e in evidence) == active
