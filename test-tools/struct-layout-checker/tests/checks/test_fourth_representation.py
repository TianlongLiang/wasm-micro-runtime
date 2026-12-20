"""Copy evidence regressions from the fourth review."""

import pytest


@pytest.mark.parametrize(
    "kind,size,status",
    [("float", 4, "unverified"), ("float", 8, "mismatch"), ("int", 4, "verified")],
)
@pytest.mark.parametrize("copied", [True, False])
def test_float_integer_raw_copy_requires_review(kind, size, status, copied):
    from .helpers import fixture, memory

    reg, guest, records = fixture()
    guest["params"][0]["pointee"] = {"kind": kind, "size": size, "align": 4, "signed": False}
    reg["function"]["params"][1]["pointee"] = {"kind": "void"}
    reg["function"]["memory_evidence"] = [
        {
            "kind": "record_cast",
            "param": 0,
            "copy": copied,
            "copy_complete": True,
            "native_type": {"kind": "int", "size": 4, "align": 4, "signed": False},
        }
    ]
    findings, _ = memory(reg, guest, records, records)
    if not copied and kind == "float":
        status = "mismatch"
    active = [f for f in findings if f["status"] in ("mismatch", "unverified")]
    assert (active[0]["status"] if active else "verified") == status
    if copied and kind == "float" and size == 4:
        assert active[0]["code"] == "LAYOUT_COPY_REPRESENTATION"


@pytest.mark.parametrize("copied", [False, True])
@pytest.mark.parametrize("array", [False, True])
@pytest.mark.parametrize("offset", [0, 4])
def test_float_integer_copy_rule_preserves_measured_record_differences(copied, array, offset):
    from utils.checks.compare import compare_record

    def record(kind, at):
        typ = {"kind": kind, "size": 4, "align": 4, "signed": False}
        if array:
            typ = {"kind": "array", "size": 8, "align": 4, "count": 2, "element": typ}
        return {
            "name": "Packet",
            "size": 12,
            "align": 4,
            "endian": "little",
            "fields": [{"name": "data", "offset": at, "type": typ}],
        }

    issues = compare_record(
        record("float", 0), record("int", offset), "param[0]", by_value_copy=copied
    )
    assert any(f["status"] == "mismatch" for f in issues) == (not copied or offset != 0), issues
    assert any(f["code"] == "LAYOUT_COPY_REPRESENTATION" for f in issues) == copied, issues
