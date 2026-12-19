"""Pointer roles are independent of the lowered i32 call representation."""

from .helpers import fixture, memory, pointer, scalar


def test_infers_corresponding_record_pointers():
    reg, guest, records = fixture()
    findings, checked = memory(reg, guest, records, records)
    assert findings == []
    assert checked == [
        {"path": "param[0]", "guest": "R", "native": "R", "guest_size": 4, "native_size": 4}
    ]


def test_returned_guest_pointer_needs_observed_conversion():
    reg, guest, records = fixture()
    guest["result"] = pointer(scalar())
    findings, _ = memory(reg, guest, records, records)
    assert any(f["path"] == "result" and f["status"] == "unverified" for f in findings)


def test_integer_facade_needs_observed_conversion():
    reg, guest, records = fixture()
    reg["function"]["params"][1] = scalar()
    reg["signature"] = "(ii)i"
    findings, _ = memory(reg, guest, records, records)
    assert any(f["status"] == "unverified" for f in findings)


def test_guest_role_drift_and_missing_guest_never_pass():
    reg, guest, records = fixture()
    guest["params"][0] = scalar()
    findings, _ = memory(reg, guest, records, records)
    assert any(f["code"] == "MEMORY_ROLE" for f in findings)
    findings, _ = memory(reg, None, records, records)
    assert any(f["status"] == "unverified" for f in findings)


def test_void_buffer_infers_length_from_signature():
    reg, guest, records = fixture()
    for function, index in [(reg["function"], 1), (guest, 0)]:
        function["params"][index] = pointer({"kind": "void"})
    assert memory(reg, guest, records, records)[0] == []
    reg["signature"] = "(*i)i"
    assert any(f["status"] == "unverified" for f in memory(reg, guest, records, records)[0])
    # A malformed signature cannot prove a byte buffer from its prefix.
    reg["signature"] = "(*~)invalid"
    assert any(f["code"] == "MEMORY_ROLE" for f in memory(reg, guest, records, records)[0])


def test_scalar_offset_observation_compares_width():
    reg, guest, records = fixture()
    reg["signature"] = "(ii)i"
    reg["function"]["params"][1] = scalar()
    guest["params"][0] = pointer(scalar())
    reg["function"]["memory_evidence"] = [{"param": 0, "kind": "offset", "native_type": scalar()}]
    assert memory(reg, guest, records, records)[0] == []
    reg["function"]["memory_evidence"][0]["native_type"]["size"] = 8
    assert any(f["status"] == "mismatch" for f in memory(reg, guest, records, records)[0])


def test_record_array_validation_type_must_match_pointee():
    reg, guest, records = fixture()
    reg["signature"] = "(*i)i"
    reg["function"]["memory_evidence"] = [
        {
            "param": 0,
            "kind": "record_array",
            "native": "Other",
            "count_param": 1,
            "units": "elements",
        }
    ]
    findings, checked = memory(reg, guest, records, records)
    assert checked == []
    assert any(f["code"] == "MEMORY_EVIDENCE" for f in findings)
    reg["function"]["memory_evidence"][0]["native"] = "R_t"
    reg["function"]["params"][1]["pointee"]["spelling"] = "const R_t"
    assert memory(reg, guest, records, records)[0] == []


def test_raw_integer_import_does_not_prove_or_disprove_a_pointer_role():
    reg, guest, records = fixture()
    guest["params"][0] = scalar()
    guest["raw_import"] = True
    issues, _ = memory(reg, guest, records, records)
    assert [(f["status"], f["code"]) for f in issues] == [("unverified", "MEMORY_ROLE")]


def test_variadic_tail_requires_a_byte_buffer_conversion():
    reg, guest, records = fixture()
    guest["params"] = [dict(pointer(dict(scalar(), size=1)), variadic_buffer=True)]
    reg["function"]["params"][1:] = [pointer({"kind": "void"})]
    reg["signature"] = "(*)i"
    assert memory(reg, guest, records, records)[0] == []
    for signature in ("(i)i", "($)i"):
        reg["signature"] = signature
        assert any(f["status"] == "mismatch" for f in memory(reg, guest, records, records)[0])


def test_byte_length_does_not_override_a_wider_scalar_access():
    reg, guest, records = fixture()
    byte = dict(scalar(), size=1, align=1)
    reg["signature"] = "(*~)i"
    reg["function"]["params"][1:] = [pointer(byte), scalar()]
    guest["params"] = [pointer(byte), scalar()]
    reg["function"]["memory_evidence"] = []
    assert memory(reg, guest, records, records)[0] == []
    reg["function"]["memory_evidence"] = [
        {"kind": "record_cast", "param": 0, "native_type": scalar()}
    ]
    issues, _ = memory(reg, guest, records, records)
    assert any(f["code"] == "LAYOUT" for f in issues)


def test_string_conversion_requires_guest_bytes_even_if_wrapper_ignores_them():
    reg, guest, records = fixture()
    reg["signature"] = "($i)i"
    reg["function"]["params"][1] = pointer(dict(scalar(), size=1, align=1))
    reg["function"]["memory_evidence"] = [{"kind": "unused_pointer", "param": 0}]
    findings, _ = memory(reg, guest, records, records)
    assert [(f["code"], f["status"]) for f in findings] == [("MEMORY_ROLE", "mismatch")]


def test_reinterpretation_keeps_independent_record_length_mismatches():
    reg, guest, records = fixture()
    reg["function"]["memory_evidence"] = [
        {"kind": "typed_reinterpretation", "param": 0},
        {"kind": "record_array", "param": 0, "native": "R", "count_param": 1, "units": "elements"},
    ]
    findings, _ = memory(reg, guest, records, records)
    assert {(f["code"], f["status"]) for f in findings} >= {
        ("MEMORY_ROLE", "unverified"),
        ("MEMORY_LENGTH", "mismatch"),
    }
