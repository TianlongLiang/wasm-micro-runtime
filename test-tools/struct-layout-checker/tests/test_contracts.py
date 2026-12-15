"""Pointer roles are independent of the lowered i32 call representation."""
import copy

import pytest

from contracts import check_memory


def scalar():
    return {"kind": "int", "size": 4, "align": 4, "signed": False}


def pointer(pointee):
    return {"kind": "pointer", "size": 8, "pointee": pointee}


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


def test_infers_corresponding_record_pointers():
    reg, guest, records = fixture()
    findings, guards = check_memory(reg, guest, {}, records, records)
    assert findings == []
    assert len(guards) == 1


@pytest.mark.parametrize("rule,expected", [
    ({"kind": "scalar"}, "MEMORY_ROLE"),
    ({"kind": "record_array", "count_param": 1, "units": "elements"}, "CONTRACT_LENGTH"),
])
def test_role_and_units_must_agree_with_the_declarations_and_wamr(rule, expected):
    reg, guest, records = fixture()
    profile = {"contracts": [{"module": "env", "field": "foo", "param": 0, **rule}]}
    findings, _ = check_memory(reg, guest, profile, records, records)
    assert any(f["code"] == expected for f in findings)


def test_returned_guest_pointer_needs_an_offset_contract():
    reg, guest, records = fixture()
    guest["result"] = pointer(scalar())
    findings, _ = check_memory(reg, guest, {}, records, records)
    assert any(f["path"] == "result" and f["status"] == "unverified" for f in findings)


def test_integer_facade_needs_explicit_mapping():
    reg, guest, records = fixture()
    reg["function"]["params"][1] = scalar()
    reg["signature"] = "(ii)i"
    findings, _ = check_memory(reg, guest, {}, records, records)
    assert any(f["status"] == "unverified" for f in findings)


def test_guest_role_drift_and_missing_guest_never_pass():
    reg, guest, records = fixture()
    guest["params"][0] = scalar()
    findings, _ = check_memory(reg, guest, {}, records, records)
    assert any(f["code"] == "MEMORY_ROLE" for f in findings)
    findings, _ = check_memory(reg, None, {}, records, records)
    assert any(f["status"] == "unverified" for f in findings)


def test_mapping_does_not_hide_observed_role_mismatch():
    reg, guest, records = fixture()
    guest["params"][0] = scalar()
    profile = {"contracts": [{"module": "env", "field": "foo", "param": 0,
                              "kind": "record", "guest": "R", "native": "R"}]}
    findings, _ = check_memory(reg, guest, profile, records, records)
    assert any(f["code"] == "MEMORY_ROLE" for f in findings)


def test_length_reference_is_checked():
    reg, guest, records = fixture()
    profile = {"contracts": [{"module": "env", "field": "foo", "param": 0,
                              "kind": "record_array", "guest": "R", "native": "R",
                              "count_param": 9, "units": "elements", "direction": "in"}]}
    findings, _ = check_memory(reg, guest, profile, records, records)
    assert any(f["code"] == "CONTRACT_LENGTH" for f in findings)


def test_void_buffer_requires_explicit_contract():
    reg, guest, records = fixture()
    for function, index in [(reg["function"], 1), (guest, 0)]:
        function["params"][index] = pointer({"kind": "void"})
    findings, _ = check_memory(reg, guest, {}, records, records)
    assert any(f["status"] == "unverified" for f in findings)
    profile = {"contracts": [{"module": "env", "field": "foo", "param": 0,
                              "kind": "buffer", "length_param": 1,
                              "units": "bytes", "direction": "inout"}]}
    assert check_memory(reg, guest, profile, records, records)[0] == []


@pytest.mark.parametrize("kind", ["buffer", "opaque_handle"])
def test_buffer_and_opaque_cannot_hide_incompatible_typed_records(kind):
    reg, guest, records = fixture()
    profile = {"contracts": [{"module": "env", "field": "foo", "param": 0,
                              "kind": kind, "reason": "reviewed", "length_param": 1,
                              "units": "bytes"}]}
    findings, _ = check_memory(reg, guest, profile, records, records)
    assert any(f["code"] in ("MEMORY_ROLE", "CONTRACT_MAPPING") for f in findings)


def test_scalar_offset_mapping_still_compares_width():
    reg, guest, records = fixture()
    reg["signature"] = "(ii)i"
    reg["function"]["params"][1] = scalar()
    guest["params"][0] = pointer(scalar())
    profile = {"native_endian": "little", "guest_endian": "little",
               "contracts": [{"module": "env", "field": "foo", "param": 0,
                              "kind": "offset", "reason": "wrapper validates output offset",
                              "native_type": scalar()}]}
    assert check_memory(reg, guest, profile, records, records)[0] == []
    profile["contracts"][0]["native_type"]["size"] = 8
    assert any(f["status"] == "mismatch" for f in check_memory(reg, guest, profile, records, records)[0])
