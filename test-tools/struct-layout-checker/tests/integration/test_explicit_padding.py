"""Explicit byte padding can occupy a measured hole in the opposite struct."""

import json

import pytest

from ..paths import ROOT
from .cli_helpers import build_api, build_guest, invoke


def check_structs(
    tmp_path, compiler, guest_fields, native_fields, use="p->kind", implementation=True
):
    guest = f"""
typedef struct {{ {guest_fields} }} Header;
typedef struct {{ unsigned seq; Header header; }} Packet;
__attribute__((import_module("env"), import_name("api")))
extern int read_packet(const Packet *);
int run(void) {{ Packet packet = {{0}}; return read_packet(&packet); }}
"""
    native = f"""
typedef struct {{ {native_fields} }} Header;
typedef struct {{ unsigned seq; Header header; }} Packet;
int wrap(wasm_exec_env_t env, const Packet *packet) {{
    const Header *p = &packet->header;
    return {use};
}}
"""
    build_api(tmp_path, guest, native, "(*)i", compiler=compiler)
    options = ["--implementation"] if implementation else []
    return invoke(tmp_path, "check", *options)


COMPACT = "unsigned char kind; unsigned count; unsigned char flags;"
PADDED = """
unsigned char kind;
unsigned char _pad0[3];
unsigned count;
unsigned char flags;
unsigned char padding[3];
"""


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
@pytest.mark.parametrize("guest_padding", [False, True])
def test_nested_struct_with_internal_and_tail_padding(tmp_path, compiler, guest_padding):
    fields = (PADDED, COMPACT) if guest_padding else (COMPACT, PADDED)
    report = check_structs(tmp_path, compiler, *fields)
    assert report["exit_code"] == 0, report["findings"]
    assert report["coverage"]["records_checked"] == 1
    assert report["imports"][0]["status"] == "verified"


@pytest.mark.parametrize(
    "change,replacement,code",
    [
        ("_pad0", "payload", "LAYOUT_FIELD"),
        ("padding", "reserved", "LAYOUT_FIELD"),
        ("_pad0[3]", "_pad0[4]", "LAYOUT"),
        ("unsigned count", "float count", "LAYOUT_TYPE"),
        ("unsigned count", "int count", "LAYOUT_SIGNEDNESS"),
        ("unsigned char flags", "signed char flags", "LAYOUT_SIGNEDNESS"),
    ],
)
def test_explicit_padding_does_not_hide_data(tmp_path, change, replacement, code):
    report = check_structs(tmp_path, "gcc", COMPACT, PADDED.replace(change, replacement))
    assert report["exit_code"] == 1, report
    assert any(
        f["code"] == code and f["status"] == "mismatch" and f["path"].startswith("param[0].header")
        for f in report["findings"]
    ), report["findings"]


def test_padding_name_cannot_excuse_an_observed_read(tmp_path):
    report = check_structs(tmp_path, "clang", COMPACT, PADDED, "p->_pad0[0]")
    assert report["exit_code"] != 0
    assert report["imports"][0]["status"] != "verified"


@pytest.mark.parametrize("member", ["kind", "_pad0[0]"])
def test_padding_reference_in_a_separate_translation_unit(tmp_path, member):
    (tmp_path / "native.h").write_text(f"typedef struct {{ {PADDED} }} Header;")
    guest = f"""
typedef struct {{ {COMPACT} }} Header;
__attribute__((import_module("env"), import_name("api"))) extern int read_header(Header *);
int run(void) {{ Header h = {{0}}; return read_header(&h); }}
"""
    native = """
#include "native.h"
extern int get_tag(const Header *p);
int wrap(wasm_exec_env_t env, const Header *p) { return get_tag(p); }
"""
    build_api(tmp_path, guest, native, "(*)i")
    (tmp_path / "service.c").write_text(f"""
#include "native.h"
int get_tag(const Header *p) {{ return p->{member}; }}
""")
    db = tmp_path / "compile_commands.json"
    (wrapper,) = json.loads(db.read_text())
    helper = dict(
        wrapper, file="service.c", arguments=["gcc", "-c", "service.c", "-o", "service.o"]
    )
    db.write_text(json.dumps([wrapper, helper]))
    report = invoke(tmp_path, "check", "--implementation")
    assert report["exit_code"] == (0 if member == "kind" else 1), report["findings"]
    if member != "kind":
        assert any(f["code"] == "LAYOUT_FIELD" for f in report["findings"])


@pytest.mark.parametrize("implementation", [False, True])
def test_wasi_address_hints_padding_keeps_enum_uncertainty(linux_build, tmp_path, implementation):
    source = tmp_path / "lookup.c"
    source.write_text("""
#include <sys/types.h>
#include <sys/socket.h>
#include <wasi/api.h>
#include "wasi_socket_ext.h"
int run(void) {
    __wasi_addr_info_hints_t hints = {0};
    __wasi_addr_info_t addr;
    __wasi_size_t n = 0;
    return __wasi_sock_addr_resolve("localhost", "", &hints, &addr, 1, &n);
}
""")
    include = ROOT / "core/iwasm/libraries/lib-socket/inc"
    build_guest(source, tmp_path, "wasm32-wasi", "-O1", "-I" + str(include))
    options = ["--implementation"] if implementation else []
    report = invoke(
        tmp_path,
        "check",
        *options,
        native_db=linux_build,
        guest_db=tmp_path / "guest_commands.json",
    )
    assert report["exit_code"] == 2, report["findings"]
    assert {i["field"] for i in report["imports"]} == {"sock_addr_resolve"}
    assert {f["code"] for f in report["findings"]} == (
        {"LAYOUT_PRIVATE_TYPE"} if implementation else {"LAYOUT_PRIVATE_TYPE", "LAYOUT_PADDING"}
    )
    assert any(f["path"] == "param[2].type" for f in report["findings"])


@pytest.mark.parametrize("name", ["_pad0", "reserved", "payload"])
@pytest.mark.parametrize("use", ["p->kind", "p->FIELD[0]"])
def test_default_padding_verdict_uses_only_declarations(tmp_path, name, use):
    native = PADDED.replace("_pad0", name)
    report = check_structs(
        tmp_path, "gcc", COMPACT, native, use.replace("FIELD", name), implementation=False
    )
    assert report["exit_code"] == 2, report["findings"]
    assert report["imports"][0]["status"] == "unverified"
    assert {f["code"] for f in report["findings"]} == {"LAYOUT_PADDING"}
