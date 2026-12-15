"""Typed comparisons must catch differences hidden by equal byte layouts."""
import copy
import shutil
import subprocess

import pytest

from compare import compare_record
from emit_asserts import generate_asserts


def integer(size=4, signed=False):
    return {"kind": "int", "size": size, "align": size, "signed": signed,
            "spelling": "unsigned int"}


def record(fields=None, **kw):
    return {"id": "a:1", "name": "T", "spelling": "struct T", "size": 8,
            "align": 4, "endian": "little", "union": False,
            "fields": fields if fields is not None else [
                {"name": "value", "offset": 0, "type": integer()}], **kw}


def codes(g, n, contract=None):
    return {f["code"] for f in compare_record(g, n, contract or {})}


def test_scalar_category_and_signedness():
    guest = record()
    native = copy.deepcopy(guest)
    native["fields"][0]["type"]["kind"] = "float"
    assert "LAYOUT_TYPE" in codes(guest, native)
    native["fields"][0]["type"] = integer(signed=True)
    assert "LAYOUT_SIGNEDNESS" in codes(guest, native)


def test_array_extents_hidden_by_padding():
    guest = record([{"name": "bytes", "offset": 0, "type": {
        "kind": "array", "size": 3, "count": 3, "element": integer(1)}}])
    native = copy.deepcopy(guest)
    native["fields"][0]["type"].update(size=4, count=4)
    assert "LAYOUT_EXTENT" in codes(guest, native)


def test_missing_nested_record_is_unverified():
    guest = record([{"name": "inner", "offset": 0,
                     "type": {"kind": "record", "record": "missing", "size": 4}}])
    results = compare_record(guest, copy.deepcopy(guest), {})
    assert any(f["status"] == "unverified" and f["code"] == "LAYOUT_EVIDENCE"
               for f in results)


def test_bitfields_and_union_remain_unverified():
    guest = record()
    guest["fields"][0]["bit_width"] = 3
    assert "LAYOUT_UNSUPPORTED" in codes(guest, copy.deepcopy(guest))
    guest = record(union=True)
    assert "LAYOUT_UNSUPPORTED" in codes(guest, copy.deepcopy(guest))


def test_alignment_endian_enum_and_missing_field():
    guest = record()
    native = copy.deepcopy(guest)
    native.update(align=8, endian="big", fields=[])
    assert {"LAYOUT_ALIGNMENT", "LAYOUT_ENDIAN", "LAYOUT_FIELD"} <= codes(guest, native)
    guest["fields"][0]["type"].update(kind="enum", values={"OK": 1})
    native = copy.deepcopy(guest)
    native["fields"][0]["type"]["values"] = {"OK": 2}
    assert "LAYOUT_ENUM" in codes(guest, native)


def test_iovec_field_mapping_and_offset_representation():
    guest = record([{"name": "buf", "offset": 0, "type": {
        "kind": "pointer", "size": 4, "pointee": integer(1)}},
                    {"name": "buf_len", "offset": 4, "type": integer()}])
    native = record([{"name": "buf_offset", "offset": 0, "type": integer()},
                     {"name": "buf_len", "offset": 4, "type": integer()}])
    contract = {"fields": {"buf": "buf_offset", "buf_len": "buf_len"},
                "representations": {"buf": "wasm32_offset"}}
    assert compare_record(guest, native, contract) == []
    contract["fields"] = {"buf": "buf_len", "buf_len": "buf_offset"}
    assert "LAYOUT" in codes(guest, native, contract)


def test_guards_cover_alignment_size_member_and_extents():
    guest = record([{"name": "bytes", "offset": 0, "type": {
        "kind": "array", "size": 4, "count": 4, "element": integer(1)}}])
    text = generate_asserts([{"record": guest, "guest": guest, "contract": {}}], "abc")
    assert "sizeof(struct T) == 8" in text
    assert "_Alignof(struct T) == 4" in text
    assert "offsetof(struct T, bytes) == 0" in text
    assert "sizeof(((struct T *)0)->bytes) == 4" in text
    assert "sizeof(((struct T *)0)->bytes) / sizeof(((struct T *)0)->bytes[0]) == 4" in text
    assert "abc" in text


def test_embedded_recursive_pointer_needs_explicit_representation():
    guest = record([{"name": "next", "offset": 0, "type": {
        "kind": "pointer", "size": 4, "pointee": {"kind": "record", "record": "a:1"}}}])
    assert "LAYOUT_POINTER" in codes(guest, copy.deepcopy(guest))


@pytest.mark.skipif(not shutil.which("gcc"), reason="Needs gcc")
def test_guards_compile_and_reject_actual_host_drift(tmp_path):
    guest = record([{"name": "value", "offset": 0, "type": integer()}], size=4)
    guards = generate_asserts([{"record": guest, "guest": guest, "contract": {}}], "input-hash")
    source = tmp_path / "guards.c"
    for actual, expected in (("unsigned int", 0), ("unsigned long long", 1)):
        source.write_text("struct T { " + actual + " value; };\n" + guards)
        result = subprocess.run(["gcc", "-std=c11", "-c", str(source), "-o", str(tmp_path / "out.o")],
                                capture_output=True, text=True)
        assert (result.returncode != 0) == bool(expected)


def test_nested_guard_generation():
    inner = record(name="Inner", id="inner", spelling="struct Inner", size=4)
    outer = record([{"name": "inside", "offset": 0,
                     "type": {"kind": "record", "record": "inner", "size": 4}}])
    contract = {"guest_records": {"inner": inner}, "native_records": {"inner": inner}}
    text = generate_asserts([{"record": outer, "guest": outer, "contract": contract}])
    assert "offsetof(struct Inner, value) == 0" in text


def test_dwarf_missing_alignment_is_optional_for_outer_and_nested_records():
    inner = record(id="inner", size=4, align=None)
    outer = record([{"name": "inside", "offset": 0,
                     "type": {"kind": "record", "record": "inner", "size": 4}}], align=None)
    contract = {"guest_records": {"inner": inner}, "native_records": {"inner": inner}}
    strict = compare_record(outer, copy.deepcopy(outer), contract)
    assert any(f["code"] == "LAYOUT_EVIDENCE" for f in strict)
    assert compare_record(outer, copy.deepcopy(outer), {**contract, "dwarf": True}) == []


def test_dwarf_compares_alignment_when_both_values_exist():
    guest, native = record(align=4), record(align=8)
    assert "LAYOUT_ALIGNMENT" in codes(guest, native, {"dwarf": True})
