"""Infer pointer roles only from signatures or compiler body evidence."""
import copy

from .helpers import extract, fixture, memory, pointer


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
    assert fn(facts, 'read_handle')['memory_evidence'] == []
    assert fn(facts, 'aliased_handle')['memory_evidence'] == []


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
    reg['function']['memory_evidence'] = [{'record': 'host:1', 'offset_field': 'buf_offset'}]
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
    for name in ('malloc_wrapper', 'calloc_wrapper', 'realloc_wrapper'):
        assert {'kind': 'result_offset'} not in fn(unit, name)['memory_evidence']
