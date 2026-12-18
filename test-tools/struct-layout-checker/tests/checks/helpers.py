"""Build small guest and host types for memory checks."""
import copy

from utils.checks.contracts import check_memory


def scalar():
    return {"kind": "int", "size": 4, "align": 4, "signed": False}


def pointer(pointee):
    return {"kind": "pointer", "size": 4, "pointee": pointee}


def fixture():
    rec = {"id": "host:1", "name": "R", "spelling": "struct R", "size": 4,
           "align": 4, "endian": "little", "union": False,
           "fields": [{"name": "v", "offset": 0, "type": scalar()}]}
    typ = pointer({"kind": "record", "record": "host:1", "size": 4})
    function = {"name": "foo", "params": [pointer({"kind": "void"}), typ, scalar()]}
    reg = {"module": "env", "field": "foo", "signature": "(*~)i", "mode": "normal",
           "function": function}
    guest = {"name": "foo", "params": [copy.deepcopy(typ), scalar()]}
    return reg, guest, {"host:1": rec}


def memory(reg, guest, native_records, guest_records):
    native_unit = {"endian": "little", "records": list(native_records.values())}
    guest_unit = {"endian": "little", "records": list(guest_records.values())}
    return check_memory(reg, guest, native_unit, guest_unit)
