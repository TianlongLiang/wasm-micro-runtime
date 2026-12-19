"""Incomplete records cannot suppress results for other imports."""

import json

import pytest

from .cli_helpers import build_guest, build_native, invoke


def build_modules(tmp, flexible=False):
    first = "typedef struct { unsigned x; } Position;\n"
    second = (
        "typedef struct { unsigned n; char bytes[]; } Message;\n"
        if flexible
        else "typedef struct { unsigned n; } Message;\n"
    )
    (tmp / "api.h").write_text(first + second)
    source = tmp / "guest.c"
    source.write_text(
        '#include "api.h"\nextern void update(Position *); extern void post(Message *);'
        "void run(void) { update(0); post(0); }"
    )
    build_guest(source, tmp, "wasm32")
    (tmp / "native.c").write_text(first)
    build_native(tmp)
    (tmp / "message.c").write_text(second)
    db = tmp / "compile_commands.json"
    (entry,) = json.loads(db.read_text())
    db.write_text(
        json.dumps(
            [
                entry,
                dict(
                    entry, file="message.c", arguments=["gcc", "-c", "message.c", "-o", "message.o"]
                ),
            ]
        )
    )


def layout(tmp, *options):
    return invoke(tmp, "layout", *options, native_source="native.c")


def test_missing_native_record_does_not_hide_other_imports(tmp_path):
    build_modules(tmp_path)
    result = layout(tmp_path)
    assert result["exit_code"] == 2
    assert {i["field"]: i["status"] for i in result["imports"]} == {
        "update": "verified",
        "post": "unverified",
    }
    assert result["coverage"]["records_checked"] == 1
    assert "Message" in result["findings"][0]["message"]


def test_choose_a_different_source_per_record(tmp_path):
    build_modules(tmp_path)
    result = layout(tmp_path, "--native-source", "Message=message.c")
    assert result["exit_code"] == 0, result
    assert result["coverage"]["records_checked"] == 2


def test_failed_guest_probe_cannot_hide_real_native_mismatch(tmp_path):
    build_modules(tmp_path, flexible=True)
    (tmp_path / "native.c").write_text("typedef struct { short x; } Position;")
    result = layout(tmp_path, "--native-source", "Message=message.c")
    assert result["exit_code"] == 1
    assert {i["field"]: i["status"] for i in result["imports"]} == {
        "update": "mismatch",
        "post": "unverified",
    }
    assert any("flexible" in f["message"] for f in result["findings"])


@pytest.mark.parametrize("flags", [[], ["-P"]])
def test_opt_in_header_covers_payload_outside_imports(tmp_path, flags):
    build_modules(tmp_path)
    header = tmp_path / "api.h"
    header.write_text(header.read_text() + "typedef struct { int tag; } Packet;\n")
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32", *flags)
    (tmp_path / "native.c").write_text(header.read_text().replace("int tag", "float tag"))
    assert layout(tmp_path)["exit_code"] == 0
    result = layout(tmp_path, "--shared-header", header)
    assert result["exit_code"] == 1, result
    assert any(f["path"] == "Packet.tag" and f["code"] == "LAYOUT_TYPE" for f in result["findings"])
    assert layout(tmp_path, "--shared-header", "missing.h")["exit_code"] == 2


def test_forward_declaration_cannot_suppress_other_checks(tmp_path):
    build_modules(tmp_path)
    (tmp_path / "api.h").write_text(
        "typedef struct { unsigned x; } Position; typedef struct Opaque Message;\n"
    )
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32")
    report = layout(tmp_path)
    assert report["exit_code"] == 2
    assert report["coverage"].get("records_checked") == 1, report
    assert any(f.get("field") == "post" for f in report["findings"])


@pytest.mark.parametrize(
    "native_members,expected",
    [
        ("unsigned long long raw; struct { unsigned short x,y; } point; float level;", 0),
        ("float level; struct { unsigned short x,y; } point; unsigned long long raw;", 0),
        ("unsigned long long raw; struct { unsigned short x,y; } point;", 1),
        (
            "unsigned long long raw; struct { unsigned short x,y; } point; float level; unsigned extra;",
            1,
        ),
    ],
)
def test_linked_import_checks_all_union_members(tmp_path, native_members, expected):
    common = """#pragma pack(push,4)
typedef struct { unsigned event_id; unsigned kind; union { MEMBERS } payload; } Event;
#pragma pack(pop)
"""
    guest = common.replace(
        "MEMBERS", "unsigned long long raw; struct { unsigned short x,y; } point; float level;"
    )
    (tmp_path / "guest.c").write_text(
        guest + "extern void update(Event *); void run(void) {update(0);}"
    )
    native = common.replace("MEMBERS", native_members)
    (tmp_path / "native.c").write_text(
        native
        + """
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol { const char *symbol; void *func_ptr; const char *signature; void *attachment; } NativeSymbol;
static void update(wasm_exec_env_t env,Event *p) {p->event_id = 0;}
static NativeSymbol symbols[]={{"update",update,"(*)",0}};
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
void install(void) {wasm_runtime_register_natives("env",symbols,1);}
"""
    )
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32")
    build_native(tmp_path)
    report = invoke(tmp_path)
    assert report["exit_code"] == expected, report
    if expected == 0:
        assert report["imports"][0]["records"][0]["union_layout_only"] is True
        assert report["imports"][0]["records"][0]["union_member_coverage"] == "both-declarations"
        portable = layout(tmp_path)
        assert portable["exit_code"] == 0, portable
        assert portable["imports"][0]["records"][0]["union_member_coverage"] == "guest-declarations"
    else:
        assert any(f["code"] == "LAYOUT_FIELD" for f in report["findings"])


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize(
    "count,element,expected,path",
    [
        ("unsigned short", "unsigned char", 2, None),
        ("unsigned", "unsigned char", 1, "param[0].count"),
        ("unsigned short", "signed char", 1, "param[0].bytes[]"),
    ],
)
def test_flexible_tail_preserves_fixed_header_and_element_checks(
    tmp_path, compiler, count, element, expected, path
):
    guest = tmp_path / "guest.c"
    guest.write_text("""
struct Packet { unsigned short count; unsigned char bytes[]; };
extern int consume(struct Packet *);
int run(void) { static struct Packet p = {0}; return consume(&p); }
""")
    (tmp_path / "native.c").write_text(f"""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {{const char *symbol; void *func_ptr;
    const char *signature; void *attachment;}} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
struct Packet {{ {count} count; {element} bytes[]; }};
static int wrap(wasm_exec_env_t env, struct Packet *p) {{ return p->count; }}
static NativeSymbol table[] = {{{{"consume", wrap, "(*)i", 0}}}};
void install(void) {{ wasm_runtime_register_natives("env", table, 1); }}
""")
    build_guest(guest, tmp_path, "wasm32")
    build_native(tmp_path, compiler=compiler)
    for command in ("check", "layout"):
        report = invoke(tmp_path, command)
        assert report["exit_code"] == expected, report
        assert report["coverage"]["records_checked"] == 0
        assert report["coverage"]["native_records_probed"] == 1
        assert any(
            f["status"] == "unverified"
            and f["path"] == "param[0].bytes"
            and "flexible" in f["message"]
            for f in report["findings"]
        )
        if path:
            assert any(f["status"] == "mismatch" and f["path"] == path for f in report["findings"])
