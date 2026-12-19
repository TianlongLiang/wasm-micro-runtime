"""Exercise compiler measurements through the CLI, including cross compilation."""

import json
import shutil
import subprocess

import pytest

from .cli_helpers import build_guest, build_native, build_sample, invoke, link_guest


def shared_build(build, native_type="unsigned", *options):
    (build / "data.h").write_text("""
typedef struct Leaf { ELEMENT a[2][3]; } Leaf;
enum State { First = 1, Last = LIMIT };
typedef struct { Leaf child; enum State state; } Message;
struct Unused { int irrelevant; };
""")
    (build / "native.c").write_text(f'#define ELEMENT {native_type}\n#include "data.h"\n')
    (build / "guest.c").write_text("""
#define ELEMENT unsigned
#define LIMIT 8
#include "data.h"
extern void deliver(Message *);
__attribute__((export_name("run"))) void run(void) {
    Message message = {0};
    deliver(&message);
}
""")
    build_guest(build / "guest.c", build, "wasm32")
    build_native(build, *(options or ["-DLIMIT=8"]))


def test_portable_layout_only_needs_native_compilation(tmp_path):
    shared_build(tmp_path)
    db = tmp_path / "compile_commands.json"
    commands = json.loads(db.read_text())
    # Model a cross compiler with a vendor-only flag and no Clang driver queries.
    driver = tmp_path / "ccac"
    driver.write_text(
        '#!/bin/sh\n[ "$1" = "-vendor" ] || exit 9\nshift\n'
        'case " $* " in *" -c "*) exec gcc "$@" ;; *) exit 10 ;; esac\n'
    )
    driver.chmod(0o755)
    commands[0]["arguments"][:1] = [str(driver), "-vendor"]
    db.write_text(json.dumps(commands))
    before = {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    result = invoke(tmp_path, "layout")
    assert result["exit_code"] == 0, result
    assert result["scope"] == "layout"
    assert result["coverage"]["records_checked"] == 1
    assert result["coverage"]["native_records_probed"] == 2
    assert result["coverage"]["guest_records_probed"] == 2
    assert result["imports"][0]["records"][0]["native_size"] == 28
    assert {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before
    assert invoke(tmp_path)["exit_code"] == 2


@pytest.mark.parametrize(
    "typ,flags,code",
    [
        ("float", ["-DLIMIT=8"], "LAYOUT_TYPE"),
        ("int", ["-DLIMIT=8"], "LAYOUT_SIGNEDNESS"),
        ("unsigned", ["-DLIMIT=9"], "LAYOUT_ENUM"),
        ("unsigned short", ["-DLIMIT=8"], "LAYOUT"),
    ],
)
def test_layout_measures_nested_and_enum_fields(tmp_path, typ, flags, code):
    shared_build(tmp_path, typ, *flags)
    result = invoke(tmp_path, "layout")
    assert result["exit_code"] == 1, result
    assert any(issue["code"] == code for issue in result["findings"]), result


def test_layout_requires_explicit_native_source_when_ambiguous(tmp_path):
    shared_build(tmp_path)
    db = tmp_path / "compile_commands.json"
    (first,) = json.loads(db.read_text())
    (tmp_path / "other.c").write_text("int other;")
    db.write_text(
        json.dumps([first, dict(first, file="other.c", arguments=["gcc", "-c", "other.c"])])
    )
    assert invoke(tmp_path, "layout")["exit_code"] == 2
    assert invoke(tmp_path, "layout", native_source="native.c")["exit_code"] == 0
    bad = invoke(tmp_path, "layout", native_source="other.c")
    assert bad["exit_code"] == 2
    assert "probe" in bad["findings"][0]["message"].lower()


def test_layout_requires_typed_record_coverage(tmp_path):
    shared_build(tmp_path)
    guest = tmp_path / "guest.c"
    guest.write_text("extern void event(int); void run(void) {event(0);}")
    build_guest(guest, tmp_path, "wasm32")
    result = invoke(tmp_path, "layout")
    assert result["exit_code"] == 2
    assert any(f["code"] == "NO_COVERAGE" for f in result["findings"])


@pytest.mark.parametrize("side", ["native", "guest"])
def test_both_checks_use_actual_compiler_default_enum_width(tmp_path, side):
    build_sample(tmp_path)
    db = tmp_path / ("compile_commands.json" if side == "native" else "guest_commands.json")
    (entry,) = json.loads(db.read_text())
    driver = tmp_path / "short-enum-clang"
    driver.write_text('#!/bin/sh\nexec "' + entry["arguments"][0] + '" -fshort-enums "$@"\n')
    driver.chmod(0o755)
    entry["arguments"][0] = str(driver)
    subprocess.run(entry["arguments"], cwd=tmp_path, check=True)
    if side == "guest":
        link_guest(tmp_path)
    db.write_text(json.dumps([entry]))
    result = invoke(tmp_path)
    assert result["exit_code"] == 1, result
    assert result["coverage"]["native_records_probed"] == 4
    assert result["coverage"]["guest_records_probed"] == 4
    assert any(f["path"] == "param[0].status" and f["code"] == "LAYOUT" for f in result["findings"])
    layout = invoke(tmp_path, "layout")
    assert layout["exit_code"] == 1, layout
    assert layout["coverage"]["records_checked"] == result["coverage"]["records_checked"] == 2
    assert [i["records"] for i in layout["imports"]] == [i["records"] for i in result["imports"]]


def test_portable_rejects_pointer_with_same_width_as_array(tmp_path):
    shared_build(tmp_path)
    header = tmp_path / "data.h"
    header.write_text("""typedef struct {
#ifdef __wasm__
    char bytes[8];
#else
    char *bytes;
#endif
} __attribute__((aligned(8))) Message;
""")
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32")
    build_native(tmp_path)
    result = invoke(tmp_path, "layout")
    assert result["exit_code"] != 0, result


def test_portable_follows_the_real_nested_field_type(tmp_path):
    shared_build(tmp_path)
    header = tmp_path / "data.h"
    header.write_text("""typedef struct Leaf { unsigned x; } Leaf;
typedef struct Other { float x; } Other;
#ifdef __wasm__
typedef struct { Leaf child; } Message;
#else
typedef struct { Other child; } Message;
#endif
""")
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32")
    build_native(tmp_path)
    assert invoke(tmp_path, "layout")["exit_code"] != 0


def test_gcc_full_check_with_native_headers(tmp_path):
    build_sample(tmp_path)
    db = tmp_path / "compile_commands.json"
    (entry,) = json.loads(db.read_text())
    entry["arguments"][:2] = [shutil.which("gcc"), "-fshort-enums"]
    db.write_text(json.dumps([entry]))
    subprocess.run(entry["arguments"], cwd=tmp_path, check=True)
    result = invoke(tmp_path)
    assert result["exit_code"] == 1, result
    assert result["coverage"]["providers"] == 3
    assert any(f["code"] == "LAYOUT" and f["path"] == "param[0].status" for f in result["findings"])


def test_probe_cannot_overwrite_auxiliary_build_outputs(tmp_path):
    shared_build(tmp_path)
    db = tmp_path / "compile_commands.json"
    (entry,) = json.loads(db.read_text())
    sentinel = tmp_path / "auxiliary.h"
    sentinel.write_text("build output")
    entry["arguments"].extend(["-aux-info", str(sentinel)])
    db.write_text(json.dumps([entry]))
    result = invoke(tmp_path, "layout")
    assert sentinel.read_text() == "build output"
    assert result["exit_code"] == 2


def test_probe_strips_dependency_files_and_joined_output_paths(tmp_path):
    shared_build(tmp_path)
    db = tmp_path / "compile_commands.json"
    (entry,) = json.loads(db.read_text())
    entry["arguments"][-2:] = ["-onative.o", "-MMD", "-MFapi.d", "-MT", "api"]
    db.write_text(json.dumps([entry]))
    before = (tmp_path / "native.o").read_bytes()
    assert invoke(tmp_path, "layout")["exit_code"] == 0
    assert before == (tmp_path / "native.o").read_bytes()
    assert not (tmp_path / "api.d").exists()


def test_guest_declarations_must_agree_after_compiler_measurements(tmp_path):
    shared_build(tmp_path)
    header = tmp_path / "data.h"
    header.write_text(header.read_text() + "extern void deliver(Message *);\n")
    guest = tmp_path / "guest.c"
    guest.write_text(guest.read_text().replace("extern void deliver(Message *);", ""))
    build_guest(guest, tmp_path, "wasm32")
    other = tmp_path / "also.c"
    other.write_text('#define ELEMENT unsigned\n#define LIMIT 8\n#include "data.h"\n')
    db = tmp_path / "guest_commands.json"
    (entry,) = json.loads(db.read_text())
    driver = tmp_path / "short-enum-clang"
    driver.write_text('#!/bin/sh\nexec "' + entry["arguments"][0] + '" -fshort-enums "$@"\n')
    driver.chmod(0o755)
    args = [str(driver), *entry["arguments"][1:-3], str(other), "-o", "also.o"]
    subprocess.run(args, cwd=tmp_path, check=True)
    db.write_text(json.dumps([entry, dict(entry, file=str(other), arguments=args)]))
    result = invoke(tmp_path, "layout")
    assert result["exit_code"] == 2, result
    assert any(f["code"] == "GUEST_DECLARATION" for f in result["findings"])


def test_cross_endian_layout_is_a_mismatch(tmp_path):
    shared_build(tmp_path)
    db = tmp_path / "compile_commands.json"
    (entry,) = json.loads(db.read_text())
    entry["arguments"][:1] = ["clang", "--target=armeb-none-eabi", "-ffreestanding"]
    db.write_text(json.dumps([entry]))
    subprocess.run(entry["arguments"], cwd=tmp_path, check=True)
    result = invoke(tmp_path, "layout")
    assert result["exit_code"] == 1, result
    assert any(f["code"] == "LAYOUT_ENDIAN" for f in result["findings"])


def test_layout_uses_object_byte_order_without_predefined_macros(tmp_path):
    shared_build(tmp_path, "unsigned", "-DLIMIT=8", "-U__BYTE_ORDER__")
    result = invoke(tmp_path, "layout")
    assert result["exit_code"] == 0, result


def test_reversed_scalar_storage_order_cannot_pass(tmp_path):
    # GCC can reverse struct fields while the rest of the object is little endian.
    shared_build(tmp_path)
    (tmp_path / "data.h").write_text("typedef struct { unsigned id; } Message;\n")
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32")
    build_native(tmp_path, "-fsso-struct=big-endian")
    assert invoke(tmp_path, "layout")["exit_code"] != 0


def test_vendor_options_are_not_mistaken_for_joined_output_paths(tmp_path):
    shared_build(tmp_path)
    db = tmp_path / "compile_commands.json"
    (entry,) = json.loads(db.read_text())
    driver = tmp_path / "vendor-cc"
    driver.write_text(
        '#!/bin/sh\n[ "$1" = "-one-byte-enums" ] || exit 9\nshift\nexec gcc -fshort-enums "$@"\n'
    )
    driver.chmod(0o755)
    entry["arguments"][:1] = [str(driver), "-one-byte-enums"]
    db.write_text(json.dumps([entry]))
    subprocess.run(entry["arguments"], cwd=tmp_path, check=True)
    assert invoke(tmp_path, "layout")["exit_code"] == 1


def _promoted_build(tmp_path, guest_type, native_type, compiler):
    guest = tmp_path / "guest.c"
    guest.write_text(
        guest_type
        + """
extern int api(Payload *);
int run(void) { Payload data = {0}; return api(&data); }
"""
    )
    (tmp_path / "native.c").write_text(
        native_type
        + """
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {const char *symbol; void *func_ptr;
    const char *signature; void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static int wrap(wasm_exec_env_t env, Payload *p) { return p->a; }
static NativeSymbol table[] = {{"api", wrap, "(*)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
"""
    )
    build_guest(guest, tmp_path, "wasm32")
    build_native(tmp_path, compiler=compiler)


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize("regroup", [False, True])
def test_anonymous_union_membership_is_independent_of_visit_order(tmp_path, compiler, regroup):
    guest = "typedef union { union { int a; float b; }; union { int c; float d; }; } Payload;"
    native = (
        "typedef union { union { int c; float b; }; union { int a; float d; }; } Payload;"
        if regroup
        else "typedef union { union { float d; int c; }; union { int a; float b; }; } Payload;"
    )
    _promoted_build(tmp_path, guest, native, compiler)
    report = invoke(tmp_path)
    assert report["exit_code"] == int(regroup), report
    assert report["imports"][0]["records"][0]["union_layout_only"]
    if regroup:
        assert {f["code"] for f in report["findings"]} == {"LAYOUT_TYPE"}
        assert all(
            f["guest_field_location"] and f["native_field_location"] for f in report["findings"]
        )
        assert all(f["expected"] != f["actual"] for f in report["findings"])


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize(
    "fields,expected",
    [
        ("int a; int b;", 0),
        ("int b; int a;", 1),
        ("int a; float b;", 1),
    ],
)
def test_promoted_struct_inside_anonymous_union(tmp_path, compiler, fields, expected):
    guest = """
typedef struct { unsigned tag; union { struct { int a; int b; }; long long both; }; } Payload;
_Static_assert(__builtin_offsetof(Payload, a) == __builtin_offsetof(Payload, both), "start");
_Static_assert(__builtin_offsetof(Payload, b) == __builtin_offsetof(Payload, a) + 4, "second");
"""
    native = (
        "typedef struct { unsigned tag; union { long long both; struct { "
        + fields
        + " }; }; } Payload;"
    )
    _promoted_build(tmp_path, guest, native, compiler)
    for command in ("check", "layout"):
        report = invoke(tmp_path, command)
        assert report["exit_code"] == expected, report
        assert report["coverage"]["records_checked"] == 1
        assert report["imports"][0]["records"][0]["union_layout_only"]
        if expected:
            assert any(f["path"].startswith("param[0].b") for f in report["findings"])


@pytest.mark.parametrize(
    "inner,expected",
    [
        ("union { unsigned c; int a; };", 0),
        ("union { unsigned c; float a; };", 1),
        ("struct { unsigned c; int a; };", 1),
    ],
)
def test_anonymous_union_paths_retain_nested_alternatives(tmp_path, inner, expected):
    guest = """typedef struct {
        union { struct { union { int a; unsigned c; }; int b; }; long long both; };
    } Payload;"""
    native = (
        "typedef struct { union { long long both; struct { " + inner + " int b; }; }; } Payload;"
    )
    _promoted_build(tmp_path, guest, native, "gcc")
    report = invoke(tmp_path)
    assert report["exit_code"] == expected, report
    if expected:
        assert any(f["path"] == "param[0].a" for f in report["findings"])


@pytest.mark.parametrize("native_name", ["addr", "addr_offset", "translated"])
@pytest.mark.parametrize("translate", [True, False])
def test_promoted_offset_membership_uses_the_translated_name(tmp_path, native_name, translate):
    guest = tmp_path / "guest.c"
    guest.write_text("""
struct Message { union { char *addr; unsigned bits; }; };
extern int api(struct Message *);
int run(void) { struct Message m = {0}; return api(&m); }
""")
    action = (
        "return !!wasm_runtime_addr_app_to_native(env, p->FIELD);"
        if translate
        else "return p->FIELD != 0;"
    )
    (tmp_path / "native.c").write_text(
        """
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {const char *symbol; void *func_ptr;
    const char *signature; void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
extern void *wasm_runtime_addr_app_to_native(void *, unsigned);
struct Message { union { unsigned bits; unsigned FIELD; }; };
static int wrap(wasm_exec_env_t env, struct Message *p) { ACTION }
static NativeSymbol table[] = {{"api", wrap, "(*)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""".replace("ACTION", action).replace("FIELD", native_name)
    )
    build_guest(guest, tmp_path, "wasm32")
    build_native(tmp_path)
    report = invoke(tmp_path)
    assert report["exit_code"] == (0 if translate else 1), report
    assert report["imports"][0]["records"][0]["union_layout_only"]
