"""Build small guest and host types for memory checks."""

import copy

from utils.checks.implementation import check_memory


def scalar():
    return {"kind": "int", "size": 4, "align": 4, "signed": False}


def pointer(pointee):
    return {"kind": "pointer", "size": 4, "pointee": pointee}


def fixture():
    rec = {
        "id": "host:1",
        "name": "R",
        "spelling": "struct R",
        "size": 4,
        "align": 4,
        "endian": "little",
        "union": False,
        "fields": [{"name": "v", "offset": 0, "type": scalar()}],
    }
    typ = pointer({"kind": "record", "record": "host:1", "size": 4})
    function = {"name": "foo", "params": [pointer({"kind": "void"}), typ, scalar()]}
    reg = {
        "module": "env",
        "field": "foo",
        "signature": "(*~)i",
        "mode": "normal",
        "function": function,
    }
    guest = {"name": "foo", "params": [copy.deepcopy(typ), scalar()]}
    return reg, guest, {"host:1": rec}


def memory(reg, guest, native_records, guest_records):
    native_unit = {"endian": "little", "records": list(native_records.values())}
    guest_unit = {"endian": "little", "records": list(guest_records.values())}
    return check_memory(reg, guest, native_unit, guest_unit)


BODY = """
typedef void *wasm_exec_env_t;
extern int wasm_runtime_validate_native_addr(void *, void *, unsigned long long);
extern void *wasm_runtime_addr_app_to_native(void *, unsigned);
extern unsigned wasm_runtime_addr_native_to_app(void *, void *);
typedef struct Data { unsigned value; } Data;
"""


def fn(facts, name):
    return next(f for f in facts["functions"] if f["name"] == name)
