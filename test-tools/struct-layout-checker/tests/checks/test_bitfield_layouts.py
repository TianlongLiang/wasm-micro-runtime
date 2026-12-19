"""Read bitfield representation and promoted anonymous members from real objects."""

import copy
import shutil

import pytest

from utils.checks.compare import compare_record
from utils.compiler.commands import Command
from utils.compiler.layouts import measure_records

from ..ast_helpers import extract


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_bitfields_are_measured_under_the_actual_build_flags(tmp_path, compiler):
    unit = extract(
        tmp_path,
        "struct Data { unsigned first:3; signed second:5; unsigned :0; unsigned tail:2; };",
    )
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(
        shutil.which(compiler), tmp_path / "fixture.c", ["-Wall", "-Wextra", "-Werror"], tmp_path
    )
    actual = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert [f["bit_width"] for f in actual["fields"]] == [3, 5, 2]
    assert [f["type"]["signed"] for f in actual["fields"]] == [False, True, False]
    assert compare_record(actual, actual) == []
    changed = copy.deepcopy(actual)
    changed["fields"][0]["bit_mask"] = "ff"
    assert any(f["status"] == "mismatch" for f in compare_record(actual, changed))


def test_anonymous_struct_fields_are_probed_by_promoted_names(tmp_path):
    unit = extract(
        tmp_path, "struct Data { char tag; struct { unsigned value; unsigned bits:3; }; };"
    )
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(shutil.which("gcc"), tmp_path / "fixture.c", [], tmp_path)
    actual = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert [f["name"] for f in actual["fields"]] == ["tag", "value", "bits"]
    assert actual["fields"][1]["offset"] == 4
    assert compare_record(actual, actual) == []


def test_probe_failure_is_local_comparison_evidence():
    bad = {"probe_error": "unsupported record", "location": "native.c:3"}
    report = compare_record({"size": 4, "fields": []}, bad)
    assert len(report) == 1 and report[0]["status"] == "unverified"
    assert "unsupported record" in report[0]["message"]


def test_native_default_bitfield_signedness_is_measured(tmp_path):
    unit = extract(tmp_path, "struct Data { int value:5; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(shutil.which("gcc"), tmp_path / "fixture.c", [], tmp_path)
    signed = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    command.flags = ["-funsigned-bitfields"]
    unsigned = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert signed["fields"][0]["type"]["signed"] is True
    assert unsigned["fields"][0]["type"]["signed"] is False
    assert any(f["code"] == "LAYOUT_SIGNEDNESS" for f in compare_record(signed, unsigned))


def test_native_bit_width_and_position_are_measured(tmp_path):
    unit = extract(tmp_path, "struct Data { unsigned a:3; unsigned b:5; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(shutil.which("gcc"), tmp_path / "fixture.c", [], tmp_path)
    first = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    (tmp_path / "fixture.c").write_text("struct Data { unsigned a:4; unsigned b:4; };")
    other = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert [f["bit_width"] for f in other["fields"]] == [4, 4]
    assert any(f["code"] == "LAYOUT_BITFIELD" for f in compare_record(first, other))


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_one_bit_signed_and_full_width_fields_compile_with_warnings_as_errors(tmp_path, compiler):
    unit = extract(tmp_path, "struct Data { signed a:1; unsigned b:32; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(
        shutil.which(compiler), tmp_path / "fixture.c", ["-Wall", "-Wextra", "-Werror"], tmp_path
    )
    result = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert [f["bit_width"] for f in result["fields"]] == [1, 32]


def test_anonymous_union_is_measured(tmp_path):
    unit = extract(tmp_path, "struct Data { union { unsigned a; unsigned b; }; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(shutil.which("gcc"), tmp_path / "fixture.c", [], tmp_path)
    result = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert result["anonymous_union_measured"] is True
    assert compare_record(result, result) == []
    # A stale extractor cannot establish which alternatives contain a field.
    rec["fields"][0].pop("anonymous_union_path")
    with pytest.raises(ValueError, match="rebuild the extractor"):
        measure_records(unit, {rec["id"]}, command)


def test_reversed_field_order_changes_object_masks(tmp_path):
    unit = extract(tmp_path, "struct Data { unsigned a:4; unsigned b:4; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(shutil.which("gcc"), tmp_path / "fixture.c", [], tmp_path)
    first = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    (tmp_path / "fixture.c").write_text("struct Data { unsigned b:4; unsigned a:4; };")
    second = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert first["size"] == second["size"]
    assert first["fields"][0]["bit_mask"] != second["fields"][0]["bit_mask"]
    assert any(f["code"] == "LAYOUT_BITFIELD" for f in compare_record(first, second))


def test_enum_bitfield_constants_are_compiler_measured(tmp_path):
    unit = extract(tmp_path, "enum E { LOW=1,HIGH=3 }; struct Data { enum E value:3; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(shutil.which("gcc"), tmp_path / "fixture.c", [], tmp_path)
    first = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    (tmp_path / "fixture.c").write_text("enum E { LOW=1,HIGH=4 }; struct Data { enum E value:3; };")
    second = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert any(f["code"] == "LAYOUT_ENUM" for f in compare_record(first, second))


def test_big_endian_bitfields_are_read_without_target_execution(tmp_path):
    unit = extract(tmp_path, "struct Data { unsigned a:3; unsigned b:5; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(
        shutil.which("clang"),
        tmp_path / "fixture.c",
        ["--target=armeb-none-eabi", "-ffreestanding"],
        tmp_path,
    )
    result = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert result["endian"] == "big"
    assert [f["bit_width"] for f in result["fields"]] == [3, 5]
    assert result["fields"][0]["bit_mask"].startswith("e0")


EVENT = """
#pragma pack(push, 4)
typedef struct {
 unsigned event_id;
 unsigned kind;
 union { unsigned long long raw; struct { unsigned short x,y; } point; float level; } payload;
} Event;
#pragma pack(pop)
"""


def test_nested_union_layout_is_measured_without_active_member_model(tmp_path):
    unit = extract(tmp_path, EVENT, mode="guest", flags=("--target=wasm32",))
    top = next(r for r in unit["records"] if r["name"] == "Event")
    guest_command = Command(
        "/opt/wasi-sdk/bin/clang", tmp_path / "fixture.c", ["--target=wasm32"], tmp_path
    )
    native_command = Command(shutil.which("gcc"), tmp_path / "fixture.c", [], tmp_path)
    guest = measure_records(unit, {top["id"]}, guest_command)
    native = measure_records(unit, {top["id"]}, native_command)
    assert guest[top["id"]]["size"] == native[top["id"]]["size"] == 16
    checked = []
    assert (
        compare_record(
            guest[top["id"]],
            native[top["id"]],
            guest_records=guest,
            native_records=native,
            checked=checked,
        )
        == []
    )
    assert checked[0]["union_layout_only"] is True
    assert checked[0]["union_member_coverage"] == "both-declarations"
    native[next(k for k, r in native.items() if r["union"])]["guest_schema"] = True
    checked = []
    assert (
        compare_record(
            guest[top["id"]],
            native[top["id"]],
            guest_records=guest,
            native_records=native,
            checked=checked,
        )
        == []
    )
    assert checked[0]["union_member_coverage"] == "guest-declarations"


def test_native_struct_cannot_masquerade_as_a_one_member_union(tmp_path):
    text = "typedef union { unsigned x; } Payload;"
    unit = extract(tmp_path, text)
    rec = next(r for r in unit["records"] if r["name"] == "Payload")
    command = Command(shutil.which("gcc"), tmp_path / "fixture.c", [], tmp_path)
    guest = measure_records(unit, {rec["id"]}, command)
    (tmp_path / "fixture.c").write_text(text.replace("union", "struct"))
    native = measure_records(unit, {rec["id"]}, command)
    assert guest[rec["id"]]["size"] == native[rec["id"]]["size"] == 4
    assert native[rec["id"]]["union"] == 0
    assert any(
        f["code"] == "LAYOUT_TYPE" for f in compare_record(guest[rec["id"]], native[rec["id"]])
    )


def test_enum_changes_inside_a_union_still_mismatch(tmp_path):
    text = "enum Mode { LOW=1,HIGH=2 }; union Payload { enum Mode mode; unsigned raw; };"
    unit = extract(tmp_path, text)
    rec = next(r for r in unit["records"] if r["name"] == "Payload")
    command = Command(shutil.which("gcc"), tmp_path / "fixture.c", [], tmp_path)
    guest = measure_records(unit, {rec["id"]}, command)
    (tmp_path / "fixture.c").write_text(text.replace("HIGH=2", "HIGH=3"))
    native = measure_records(unit, {rec["id"]}, command)
    assert any(
        f["code"] == "LAYOUT_ENUM" for f in compare_record(guest[rec["id"]], native[rec["id"]])
    )


def test_union_member_offset_changes_are_not_ignored():
    g = {
        "union": True,
        "size": 8,
        "align": 8,
        "endian": "little",
        "fields": [
            {"name": "value", "offset": 0, "type": {"kind": "int", "size": 4, "signed": False}}
        ],
    }
    n = copy.deepcopy(g)
    n["fields"][0]["offset"] = 4
    assert any(f["code"] == "LAYOUT" for f in compare_record(g, n))


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_signed_conversion_warnings_do_not_disable_bitfield_measurements(tmp_path, compiler):
    unit = extract(tmp_path, "struct Data { unsigned small:3; signed negative:5; _Bool ready:1; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(
        shutil.which(compiler),
        tmp_path / "fixture.c",
        ["-Wsign-conversion", "-Wconversion", "-Werror"],
        tmp_path,
    )
    actual = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert [f["bit_width"] for f in actual["fields"]] == [3, 5, 1]
    assert compare_record(actual, actual) == []


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_invalid_bool_width_is_rejected_by_build_compiler(tmp_path, compiler):
    import subprocess

    source = tmp_path / "bool.c"
    source.write_text("struct Data { _Bool ready:3; };")
    result = subprocess.run(
        [compiler, "-c", str(source), "-o", str(tmp_path / "bool.o")],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_sign_conversion_in_application_source_remains_an_error(tmp_path, compiler):
    unit = extract(tmp_path, "struct Data { unsigned value:3; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    source = tmp_path / "fixture.c"
    source.write_text(source.read_text() + "\nunsigned application_value = -1;\n")
    command = Command(shutil.which(compiler), source, ["-Wsign-conversion", "-Werror"], tmp_path)
    with pytest.raises(ValueError, match="compiler probe failed"):
        measure_records(unit, {rec["id"]}, command)


def test_bool_bitfield_with_nonstandard_declared_width_is_unverified(tmp_path):
    unit = extract(tmp_path, "struct Data { _Bool ready:1; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    # Retain a compiler extension's declared width rather than treating the
    # all-ones value of _Bool as proof of the storage occupied by the field.
    rec["fields"][0]["bit_width"] = 3
    command = Command(shutil.which("gcc"), tmp_path / "fixture.c", [], tmp_path)
    with pytest.raises(ValueError, match="declared width"):
        measure_records(unit, {rec["id"]}, command)


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_strict_bitfields_in_preprocessed_inputs(tmp_path, compiler):
    import subprocess

    unit = extract(tmp_path, "struct Data { unsigned value:3; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    source = tmp_path / "fixture.c"
    generated = tmp_path / "fixture.i"
    subprocess.run([compiler, "-E", str(source), "-o", str(generated)], check=True)
    command = Command(shutil.which(compiler), generated, ["-Wsign-conversion", "-Werror"], tmp_path)
    actual = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert actual["fields"][0]["bit_width"] == 3


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_promoted_anonymous_union_records_and_following_field(tmp_path, compiler):
    text = """struct Data {
      unsigned kind;
      union {
        struct { unsigned char addr, speed; } i2c;
        struct { unsigned hz; unsigned char mode; } spi;
      };
      unsigned tail;
    };"""
    unit = extract(tmp_path, text)
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(shutil.which(compiler), tmp_path / "fixture.c", [], tmp_path)
    actual = measure_records(unit, {rec["id"]}, command)
    root = actual[rec["id"]]
    assert root["union"] == 0
    assert [f["offset"] for f in root["fields"]] == [0, 4, 4, 12]
    assert [f.get("member_align") for f in root["fields"]] == [None, 1, 4, None]
    assert compare_record(root, root, guest_records=actual, native_records=actual) == []
    reordered = copy.deepcopy(root)
    reordered["fields"][1:3] = reversed(reordered["fields"][1:3])
    assert compare_record(root, reordered, guest_records=actual, native_records=actual) == []
    reordered["fields"][1]["member_align"] = 1
    assert compare_record(root, reordered, guest_records=actual, native_records=actual) == []
    reordered["fields"][1]["offset"] += 1
    assert any(
        f["code"] == "LAYOUT"
        for f in compare_record(root, reordered, guest_records=actual, native_records=actual)
    )
    changed = copy.deepcopy(root)
    changed["fields"][-1]["offset"] += 4
    assert any(
        f["code"] == "LAYOUT"
        for f in compare_record(root, changed, guest_records=actual, native_records=actual)
    )
    changed_records = copy.deepcopy(actual)
    inner = next(r for r in changed_records.values() if any(f["name"] == "hz" for f in r["fields"]))
    inner["fields"][0]["type"]["signed"] = True
    assert any(
        f["code"] == "LAYOUT_SIGNEDNESS"
        for f in compare_record(root, root, guest_records=actual, native_records=changed_records)
    )
    (tmp_path / "fixture.c").write_text(text.replace("union {", "struct {"))
    with pytest.raises(ValueError, match="anonymous union"):
        measure_records(unit, {rec["id"]}, command)


@pytest.mark.parametrize("warning", ["-Wmissing-variable-declarations", "-Wassign-enum"])
def test_probe_keeps_strict_clang_warnings_scoped_to_app(tmp_path, warning):
    text = "enum State { IDLE=0, BUSY=2 }; struct Data { enum State state:3; };"
    unit = extract(tmp_path, text)
    key = next(r["id"] for r in unit["records"] if r["name"] == "Data")
    source = tmp_path / "fixture.c"
    command = Command(shutil.which("clang"), source, [warning, "-Werror"], tmp_path)
    measured = measure_records(unit, {key}, command)
    assert measured[key]["fields"][0]["bit_width"] == 3
    if warning == "-Wassign-enum":
        source.write_text(text + "\nstatic enum State state = 7;\n")
    else:
        source.write_text(text + "\nint missing_declaration;\n")
    with pytest.raises(ValueError, match="compiler probe failed"):
        measure_records(unit, {key}, command)


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize("flags", [[], ["-fpack-struct=1"]])
def test_overaligned_bitfield_record_measures_without_frame_padding(tmp_path, compiler, flags):
    unit = extract(tmp_path, "struct __attribute__((aligned(128))) Data { unsigned bits:3; };")
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(shutil.which(compiler), tmp_path / "fixture.c", flags, tmp_path)
    result = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert result["size"] == result["align"] == 128
    assert result["fields"][0]["bit_width"] == 3
    assert len(bytes.fromhex(result["fields"][0]["bit_mask"])) == 128
    assert compare_record(result, result) == []


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize("member", ["enum Mode mode;", "enum Mode mode:3;"])
def test_later_macro_cannot_replace_measured_enum_values(tmp_path, compiler, member):
    text = """enum Mode { DEMO_LOW=-1, DEMO_HIGH=2 };
    struct Data { MEMBER };
    #define DEMO_LOW 0
    #define DEMO_HIGH 0
    """.replace("MEMBER", member)
    unit = extract(tmp_path, text)
    rec = next(r for r in unit["records"] if r["name"] == "Data")
    command = Command(shutil.which(compiler), tmp_path / "fixture.c", [], tmp_path)
    guest = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert guest["fields"][0]["type"]["values"] == {"DEMO_LOW": -1, "DEMO_HIGH": 2}
    (tmp_path / "fixture.c").write_text(text.replace("DEMO_LOW=-1", "DEMO_LOW=-2"))
    native = measure_records(unit, {rec["id"]}, command)[rec["id"]]
    assert "LAYOUT_ENUM" in {f["code"] for f in compare_record(guest, native)}


def test_scalar_enum_measurement_uses_constants_before_later_macros(tmp_path):
    from utils.compiler.ccac import _measure_types

    unit = extract(
        tmp_path,
        """
enum Mode { DEMO_LOW=-1, DEMO_HIGH=2 };
int wrapper(void *env, enum Mode mode) { return mode; }
#define DEMO_LOW 0
#define DEMO_HIGH 0
""",
    )
    unit["_command"] = Command(shutil.which("gcc"), tmp_path / "fixture.c", ["-m32"], tmp_path)
    functions = [f for f in unit["functions"] if f["name"] == "wrapper"]
    _measure_types(unit, functions)
    assert functions[0]["params"][1]["values"] == {"DEMO_LOW": -1, "DEMO_HIGH": 2}


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_later_macro_cannot_redirect_fields(tmp_path, compiler):
    unit = extract(
        tmp_path,
        """
struct Data { unsigned first; unsigned second; unsigned flag:1; unsigned other:1; };
#define first second
#define flag other
""",
    )
    key = next(r["id"] for r in unit["records"] if r["name"] == "Data")
    command = Command(shutil.which(compiler), tmp_path / "fixture.c", [], tmp_path)
    fields = measure_records(unit, {key}, command)[key]["fields"]
    assert [field["offset"] for field in fields[:2]] == [0, 4]
    assert fields[2]["bit_mask"] != fields[3]["bit_mask"]


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_atomic_field_without_representation_model_is_incomplete(tmp_path, compiler):
    source = "struct Data { unsigned value; };"
    command = Command(shutil.which(compiler), tmp_path / "fixture.c", [], tmp_path)
    guest_unit = extract(tmp_path, source)
    guest_rec = next(r for r in guest_unit["records"] if r["name"] == "Data")
    guest = measure_records(guest_unit, {guest_rec["id"]}, command)[guest_rec["id"]]
    native_unit = extract(tmp_path, source.replace("unsigned", "_Atomic unsigned"))
    native_rec = next(r for r in native_unit["records"] if r["name"] == "Data")
    native = measure_records(native_unit, {native_rec["id"]}, command)[native_rec["id"]]
    assert native["fields"][0]["type"]["kind"] == "unknown"
    findings = compare_record(guest, native)
    assert any(f["code"] == "LAYOUT_UNSUPPORTED" for f in findings)
    assert not any(f["status"] == "mismatch" for f in findings)
