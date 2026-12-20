"""Typed comparisons must catch differences hidden by equal byte layouts."""

import copy

import pytest

from utils.checks.compare import compare_record


def integer(size=4, signed=False):
    return {
        "kind": "int",
        "size": size,
        "align": size,
        "signed": signed,
        "spelling": "unsigned int",
    }


def record(fields=None, **kw):
    return {
        "id": "a:1",
        "name": "T",
        "spelling": "struct T",
        "size": 8,
        "align": 4,
        "endian": "little",
        "union": False,
        "fields": fields
        if fields is not None
        else [{"name": "value", "offset": 0, "type": integer()}],
        **kw,
    }


def codes(g, n, **options):
    return {f["code"] for f in compare_record(g, n, **options)}


def test_scalar_category_and_signedness():
    guest = record()
    native = copy.deepcopy(guest)
    native["fields"][0]["type"]["kind"] = "float"
    assert "LAYOUT_TYPE" in codes(guest, native)
    native["fields"][0]["type"] = integer(signed=True)
    assert "LAYOUT_SIGNEDNESS" in codes(guest, native)


def test_array_extents_hidden_by_padding():
    guest = record(
        [
            {
                "name": "bytes",
                "offset": 0,
                "type": {"kind": "array", "size": 3, "count": 3, "element": integer(1)},
            }
        ]
    )
    native = copy.deepcopy(guest)
    native["fields"][0]["type"].update(size=4, count=4)
    assert "LAYOUT_EXTENT" in codes(guest, native)


def test_missing_nested_record_is_unverified():
    guest = record(
        [{"name": "inner", "offset": 0, "type": {"kind": "record", "record": "missing", "size": 4}}]
    )
    results = compare_record(guest, copy.deepcopy(guest))
    assert any(f["status"] == "unverified" and f["code"] == "LAYOUT_EVIDENCE" for f in results)


def test_unmeasured_bitfields_remain_unverified():
    guest = record()
    guest["fields"][0]["bit_width"] = 3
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
    guest = record(
        [
            {
                "name": "buf",
                "offset": 0,
                "type": {"kind": "pointer", "size": 4, "pointee": integer(1)},
            },
            {"name": "buf_len", "offset": 4, "type": integer()},
        ]
    )
    native = record(
        [
            {"name": "buf_offset", "offset": 0, "type": integer()},
            {"name": "buf_len", "offset": 4, "type": integer()},
        ]
    )
    assert "LAYOUT_FIELD" in codes(guest, native)
    assert compare_record(guest, native, offset_fields={"buf_offset"}) == []
    native["fields"][0]["type"]["signed"] = True
    assert "LAYOUT_REPRESENTATION" in codes(guest, native, offset_fields={"buf_offset"})


def test_embedded_recursive_pointer_needs_explicit_representation():
    guest = record(
        [
            {
                "name": "next",
                "offset": 0,
                "type": {
                    "kind": "pointer",
                    "size": 4,
                    "pointee": {"kind": "record", "record": "a:1"},
                },
            }
        ]
    )
    assert "LAYOUT_POINTER" in codes(guest, copy.deepcopy(guest))


def test_missing_alignment_is_unverified():
    guest = record(align=None)
    findings = compare_record(guest, copy.deepcopy(guest))
    assert any(f["code"] == "LAYOUT_EVIDENCE" for f in findings)


def test_union_members_match_by_name_without_modeling_selection():
    guest = record(
        [
            {"name": "raw", "offset": 0, "type": integer(8)},
            {"name": "level", "offset": 0, "type": dict(integer(), kind="float")},
        ]
    )
    guest["union"] = True
    native = copy.deepcopy(guest)
    native["fields"].reverse()
    checked = []
    assert compare_record(guest, native, checked=checked) == []
    assert checked[0]["union_layout_only"] is True


def test_union_and_struct_never_match_even_for_one_member():
    guest = record()
    guest["union"] = True
    native = copy.deepcopy(guest)
    native["union"] = False
    assert "LAYOUT_TYPE" in codes(guest, native)


def test_union_member_changes_are_reported_by_name():
    guest = record(
        [
            {"name": "raw", "offset": 0, "type": integer(8)},
            {"name": "other", "offset": 0, "type": integer()},
        ]
    )
    guest["union"] = True
    native = copy.deepcopy(guest)
    native["fields"][0]["type"]["signed"] = True
    native["fields"][1]["name"] = "new"
    results = compare_record(guest, native)
    assert any(f["code"] == "LAYOUT_FIELD" and f["path"] == "other" for f in results)
    assert any(f["code"] == "LAYOUT_FIELD" and f["path"] == "new" for f in results)
    assert any(f["code"] == "LAYOUT_SIGNEDNESS" and f["path"] == "raw" for f in results)


def test_union_pointer_offset_uses_explicit_conversion_evidence():
    guest = record([{"name": "p", "offset": 0, "type": {"kind": "pointer", "size": 4}}])
    guest["union"] = True
    native = copy.deepcopy(guest)
    native["fields"][0]["type"] = integer()
    assert compare_record(guest, native, offset_fields={"p"}) == []
    assert "LAYOUT_POINTER" in codes(guest, native)
    native["fields"][0]["type"]["signed"] = True
    assert "LAYOUT_REPRESENTATION" in codes(guest, native, offset_fields={"p"})
    native["fields"][0]["type"] = integer(8)
    assert "LAYOUT_REPRESENTATION" in codes(guest, native, offset_fields={"p"})


def enum_record(values):
    return record(
        [{"name": "speed", "offset": 0, "type": dict(integer(), kind="enum", values=values)}]
    )


def test_private_enum_prefixes_pair_by_suffix():
    assert (
        compare_record(
            enum_record({"DEMO_PORT_SLOW": 0, "DEMO_PORT_FAST": 1}),
            enum_record({"SVC_PORT_SLOW": 0, "SVC_PORT_FAST": 1}),
        )
        == []
    )


def test_private_enum_value_changes_and_unpaired_names():
    guest = enum_record({"DEMO_SLOW": 0, "DEMO_FAST": 1})
    assert "LAYOUT_ENUM" in codes(guest, enum_record({"SVC_SLOW": 1, "SVC_FAST": 0}))
    results = compare_record(guest, enum_record({"SVC_LOW": 0, "SVC_HIGH": 1}))
    assert any(f["status"] == "unverified" and f["code"] == "LAYOUT_ENUM" for f in results)
    assert "LAYOUT_ENUM" in codes(guest, enum_record({"SVC_LOW": 0, "SVC_HIGH": 2}))
    assert (
        compare_record(guest, enum_record({"SVC_LOW": 1, "SVC_FAST": 0}))[0]["status"] == "mismatch"
    )
    assert "LAYOUT_EVIDENCE" in codes(enum_record({}), enum_record({}))
    assert "LAYOUT" in codes(
        guest,
        record(
            [
                {
                    "name": "speed",
                    "offset": 0,
                    "type": dict(integer(1), kind="enum", values={"SVC_SLOW": 0, "SVC_FAST": 1}),
                }
            ]
        ),
    )
    native = enum_record({"SVC_SLOW": 0, "SVC_FAST": 1})
    native["fields"][0]["type"]["signed"] = True
    assert "LAYOUT_SIGNEDNESS" in codes(guest, native)


def test_plain_char_signedness_has_actionable_record_diagnostic():
    byte = dict(integer(1, True), canonical="char", spelling="char")
    guest = record(
        [
            {
                "name": name,
                "offset": index * 3,
                "type": {"kind": "array", "size": 3, "count": 3, "element": byte.copy()},
            }
            for index, name in enumerate(("label", "name"))
        ]
    )
    native = copy.deepcopy(guest)
    for field in native["fields"]:
        field["type"]["element"]["signed"] = False
    results = compare_record(guest, native)
    assert len(results) == 1
    assert results[0]["code"] == "CHAR_SIGNEDNESS"
    assert results[0]["status"] == "mismatch"
    assert "-funsigned-char" in results[0]["message"]
    assert "uint8_t" in results[0]["message"]
    native["fields"][0]["type"]["element"]["canonical"] = "unsigned char"
    assert "LAYOUT_SIGNEDNESS" in codes(guest, native)


def test_scalar_plain_char_stays_mismatch():
    guest = record(
        [{"name": "value", "offset": 0, "type": dict(integer(1, True), canonical="char")}]
    )
    native = copy.deepcopy(guest)
    native["fields"][0]["type"]["signed"] = False
    assert any(
        f["status"] == "mismatch" and f["code"] == "CHAR_SIGNEDNESS"
        for f in compare_record(guest, native)
    )


def test_unknown_native_type_is_incomplete_even_with_known_guest_type():
    guest = record()
    native = copy.deepcopy(guest)
    native["fields"][0]["type"]["kind"] = "unknown"
    results = compare_record(guest, native)
    assert any(f["code"] == "LAYOUT_UNSUPPORTED" and f["status"] == "unverified" for f in results)
    assert not any(f["status"] == "mismatch" for f in results)
    native["fields"][0]["type"]["size"] = 8
    assert any(
        f["code"] == "LAYOUT" and f["status"] == "mismatch" for f in compare_record(guest, native)
    )


def test_root_alignment_only_requires_native_alignment():
    guest = record(align=8)
    assert compare_record(guest, record(align=4)) == []
    assert compare_record(guest, record(align=8)) == []
    assert any(
        f["status"] == "mismatch" and f["code"] == "LAYOUT_ALIGNMENT"
        for f in compare_record(record(align=1), record(align=4))
    )
    native = record(align=1, size=9)
    assert "LAYOUT" in codes(guest, native)


def test_nested_alignment_is_covered_by_offsets_and_sizes():
    nested = {"kind": "record", "record": "child", "size": 8}
    guest = record([{"name": "item", "offset": 0, "type": nested}])
    kwargs = dict(
        guest_records={"child": record(align=1)}, native_records={"child": record(align=4)}
    )
    assert compare_record(guest, copy.deepcopy(guest), **kwargs) == []
    kwargs["native_records"]["child"]["fields"][0]["offset"] = 4
    assert "LAYOUT" in codes(guest, copy.deepcopy(guest), **kwargs)


def test_private_copy_names_and_enum_forms_are_unverified():
    guest = enum_record({"DEMO_SLOW": 0, "DEMO_FAST": 1})
    guest["location"] = "shared.h:1:1"
    native = enum_record({"SVC_SLOW": 0, "SVC_FAST": 1, "SVC_COUNT": 2})
    native["location"] = "private.h:1:1"
    results = compare_record(guest, native)
    assert [(f["status"], f["code"]) for f in results] == [("unverified", "LAYOUT_PRIVATE_ENUM")]
    native["fields"][0]["type"] = integer()
    assert [(f["status"], f["code"]) for f in compare_record(guest, native)] == [
        ("unverified", "LAYOUT_PRIVATE_TYPE")
    ]
    native["fields"][0]["name"] = "mode"
    assert "LAYOUT_PRIVATE_FIELD" in codes(guest, native)
    native["location"] = guest["location"]
    assert {"LAYOUT_TYPE", "LAYOUT_FIELD"} <= codes(guest, native)


def test_private_copy_semantic_and_representation_changes_remain_mismatches():
    guest = enum_record({"DEMO_SLOW": 0, "DEMO_FAST": 1})
    guest["location"] = "shared.h:1:1"
    native = enum_record({"SVC_SLOW": 0, "SVC_FAST": 2, "SVC_COUNT": 3})
    native["location"] = "private.h:1:1"
    assert any(
        f["code"] == "LAYOUT_ENUM" and f["status"] == "mismatch"
        for f in compare_record(guest, native)
    )
    native["fields"][0]["type"] = integer(signed=True)
    assert "LAYOUT_PRIVATE_TYPE" in codes(guest, native)
    guest["fields"][0]["type"]["values"]["DEMO_LARGE"] = 1 << 31
    assert "LAYOUT_TYPE" in codes(guest, native)
    del guest["fields"][0]["type"]["values"]["DEMO_LARGE"]
    native["fields"][0]["type"] = integer(8)
    assert "LAYOUT" in codes(guest, native)
    native = copy.deepcopy(guest)
    native["fields"][0]["type"]["values"]["DEMO_COUNT"] = 2
    assert any(
        f["code"] == "LAYOUT_ENUM" and f["status"] == "mismatch"
        for f in compare_record(guest, native)
    )


def test_private_enum_sentinel_with_a_shorter_prefix():
    guest = enum_record({"DEMO_SPEED_SLOW": 0, "DEMO_SPEED_FAST": 1})
    guest["location"] = "shared.h:1:1"
    native = enum_record({"SVC_SPEED_SLOW": 0, "SVC_SPEED_FAST": 1, "SVC_COUNT": 2})
    native["location"] = "private.h:1:1"
    assert [(f["status"], f["code"]) for f in compare_record(guest, native)] == [
        ("unverified", "LAYOUT_PRIVATE_ENUM")
    ]
    native["fields"][0]["type"]["values"]["SVC_SPEED_FAST"] = 2
    assert any(f["status"] == "mismatch" for f in compare_record(guest, native))


def test_embedded_pointer_unsigned_offset_is_incomplete_without_conversion():
    guest = record([{"name": "data", "offset": 0, "type": {"kind": "pointer", "size": 4}}])
    native = record([{"name": "data", "offset": 0, "type": integer()}])
    results = compare_record(guest, native)
    assert [(f["status"], f["code"]) for f in results] == [("unverified", "LAYOUT_POINTER")]
    assert compare_record(guest, native, offset_fields={"data"}) == []
    native["fields"][0]["type"]["signed"] = True
    assert "LAYOUT_TYPE" in codes(guest, native)
    native["fields"][0]["type"] = integer(8)
    assert {"LAYOUT", "LAYOUT_TYPE"} <= codes(guest, native)
    native["fields"][0].update(type=integer(), offset=4)
    assert {"LAYOUT", "LAYOUT_TYPE"} <= codes(guest, native)


def test_private_copy_renaming_does_not_hide_a_field_reordering():
    guest = record(
        [
            {"name": "first", "offset": 0, "type": integer()},
            {"name": "second", "offset": 4, "type": integer()},
        ],
        location="shared.h:1:1",
    )
    native = copy.deepcopy(guest)
    native["location"] = "private.h:1:1"
    for name, expected in [("length", "LAYOUT_PRIVATE_FIELD"), ("second", "LAYOUT_FIELD")]:
        native["fields"][0]["name"] = name
        native["fields"][1]["name"] = "first" if name == "second" else "count"
        results = compare_record(guest, native)
        assert {f["code"] for f in results} == {expected}
        assert all(
            f["status"] == ("mismatch" if name == "second" else "unverified") for f in results
        )
    native["fields"][0]["name"] = "count"
    native["fields"][1]["name"] = "first"
    assert "LAYOUT_FIELD" in codes(guest, native)


@pytest.mark.parametrize(
    "value,signed,expected",
    [
        (2, True, "LAYOUT_PRIVATE_TYPE"),
        (2, False, "LAYOUT_PRIVATE_TYPE"),
        (-1, False, "LAYOUT_TYPE"),
        (-1, True, "LAYOUT_PRIVATE_TYPE"),
        (2147483647, True, "LAYOUT_PRIVATE_TYPE"),
        (2147483648, True, "LAYOUT_TYPE"),
        (4294967295, False, "LAYOUT_PRIVATE_TYPE"),
        (None, True, "LAYOUT_EVIDENCE"),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_private_enum_integer_requires_representable_values(value, signed, expected, reverse):
    guest = enum_record({"DEMO_ONE": 0, "DEMO_LAST": value})
    guest["location"] = "shared.h:1:1"
    guest["fields"][0]["type"]["signed"] = value == -1
    native = copy.deepcopy(guest)
    native["location"] = "private.h:1:1"
    native["fields"][0]["type"] = integer(signed=signed)
    if reverse:
        guest, native = native, guest
    assert expected in codes(guest, native)
    native["location"] = guest["location"]
    assert "LAYOUT_TYPE" in codes(guest, native)


def explicit_padding():
    head = {"name": "tag", "offset": 0, "type": integer(1)}
    gap = {
        "name": "_pad",
        "offset": 1,
        "type": {"kind": "array", "count": 3, "size": 3, "element": integer(1)},
        "referenced": False,
    }
    end = {"name": "count", "offset": 4, "type": integer()}
    return record([head, end]), record([copy.deepcopy(head), gap, copy.deepcopy(end)])


def test_padding_exception_retains_other_differences():
    guest, native = explicit_padding()
    assert not compare_record(guest, native, implementation=True)
    native.update(align=8, endian="big")
    native["fields"][2]["type"]["signed"] = True
    assert codes(guest, native, implementation=True) == {
        "LAYOUT_ALIGNMENT",
        "LAYOUT_ENDIAN",
        "LAYOUT_SIGNEDNESS",
    }


@pytest.mark.parametrize("name", ["pad", "__padding", "pad_2", "_pad0"])
def test_single_byte_of_explicit_padding(name):
    guest, native = explicit_padding()
    for item in (guest, native):
        item["fields"][0]["type"] = dict(kind="array", size=3, count=3, element=integer(1))
    native["fields"][1].update(name=name, offset=3, type=integer(1))
    assert not compare_record(guest, native, implementation=True)
    native["fields"][1]["type"] = dict(integer(1), kind="bool")
    assert "LAYOUT_FIELD" in codes(guest, native, implementation=True)


@pytest.mark.parametrize(
    "case",
    [
        "missing_offset",
        "missing_width",
        "overlap",
        "partial",
        "unknown_count",
        "unknown_use",
        "larger",
        "union",
        "anonymous_union",
        "bitfield",
        "guest_schema",
        "nonbyte",
        "flexible",
    ],
)
def test_padding_requires_complete_ordinary_storage(case):
    guest, native = explicit_padding()
    pad = native["fields"][1]
    if case == "missing_offset":
        guest["fields"][0]["offset"] = None
    elif case == "missing_width":
        guest["fields"][0]["type"]["size"] = None
    elif case == "overlap":
        guest["fields"][0]["type"] = integer(2)
    elif case == "partial":
        pad["type"].update(size=2, count=2)
    elif case == "unknown_count":
        pad["type"].pop("count")
    elif case == "unknown_use":
        pad.pop("referenced")
    elif case == "larger":
        native["size"] = 12
    elif case == "union":
        guest["union"] = native["union"] = True
    elif case == "anonymous_union":
        guest["anonymous_union"] = True
    elif case == "bitfield":
        guest["fields"][0]["bit_width"] = 1
    elif case == "guest_schema":
        native["guest_schema"] = True
    elif case == "nonbyte":
        pad["type"]["element"] = integer(2)
    elif case == "flexible":
        pad["type"]["count"] = 0
    assert "LAYOUT_FIELD" in codes(guest, native, implementation=True)


def test_padding_in_both_declarations_still_compares_extents():
    _, guest = explicit_padding()
    native = copy.deepcopy(guest)
    native["fields"][1]["type"].update(count=2, size=2)
    assert "LAYOUT_EXTENT" in codes(guest, native)
    assert "LAYOUT_EXTENT" in codes(guest, native, implementation=True)


@pytest.mark.parametrize("side", ["guest", "native"])
def test_interface_reports_a_one_sided_gap_and_keeps_other_comparisons(side):
    compact, padded = explicit_padding()
    guest, native = (padded, compact) if side == "guest" else (compact, padded)
    (gap,) = compare_record(guest, native, "param[0]")
    assert (gap["status"], gap["code"], gap["path"]) == (
        "unverified",
        "LAYOUT_PADDING",
        "param[0]._pad",
    )
    assert side in gap["message"] and "[1, 4)" in gap["message"]
    native["fields"][-1]["type"]["signed"] = True
    issues = compare_record(guest, native)
    assert {(f["code"], f["status"]) for f in issues} == {
        ("LAYOUT_SIGNEDNESS", "mismatch"),
        ("LAYOUT_PADDING", "unverified"),
    }
