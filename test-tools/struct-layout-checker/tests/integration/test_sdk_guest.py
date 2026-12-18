"""Guest SDK facades must preserve the ABI and expose shared pointer types."""

import copy

import pytest

from utils.checks.signatures import check_lowering
from ..ast_helpers import extract
from .cli_helpers import build_guest
from utils.compiler.discovery import read_imports


@pytest.mark.parametrize("kind", ["float", "double"])
@pytest.mark.parametrize(
    "body", ["return raw((int)p, value);", "int result = raw((int)p, value); return result;"]
)
def test_floating_facade_and_local_return(tmp_path, kind, body):
    facts = extract(
        tmp_path,
        f"""
__attribute__((import_module("api"),import_name("scale")))
extern int raw(int p, {kind} value);
static inline int scale({kind} *p, {kind} value) {{ {body} }}
int run(void) {{ {kind} value=0; return scale(&value, 1); }}
""",
        mode="guest",
        flags=("--target=wasm32-unknown-unknown",),
    )
    fn = next(f for f in facts["functions"] if f["name"] == "scale")
    assert fn.get("forwarding_import", {}).get("field") == "scale"


@pytest.mark.parametrize(
    "body",
    [
        "int result = raw((int)p, value); result++; return result;",
        "int result = raw((int)p, value); return result + 1;",
        "return raw((int)p, (float)(int)value);",
        "return raw((int)p + 4, value);",
    ],
)
def test_changed_call_or_return_is_not_a_facade(tmp_path, body):
    facts = extract(
        tmp_path,
        f"""
__attribute__((import_module("api"),import_name("scale")))
extern int raw(int p, float value);
static inline int scale(float *p, float value) {{ {body} }}
int run(void) {{ float value=0; return scale(&value, 1); }}
""",
        mode="guest",
        flags=("--target=wasm32-unknown-unknown",),
    )
    fn = next(f for f in facts["functions"] if f["name"] == "scale")
    assert "forwarding_import" not in fn


def test_referenced_system_header_imports_are_discovered(tmp_path):
    (tmp_path / "sdk.h").write_text(
        "#pragma clang system_header\nextern void *allocate(unsigned);\nextern void *unused(unsigned);\n"
    )
    facts = extract(
        tmp_path,
        '#include "sdk.h"\nvoid *run(void) {return allocate(8);}',
        mode="guest",
        flags=("--target=wasm32-unknown-unknown",),
    )
    fns = {f["name"]: f for f in facts["functions"]}
    assert fns["allocate"].get("field") == "allocate"
    assert "field" not in fns["unused"]


def test_wasm32_variadic_buffer_matches_real_linked_signature(tmp_path):
    from utils.checks.guest import find_candidates

    facts = extract(
        tmp_path,
        """
__attribute__((import_module("log"),import_name("log")))
int log_message(int level, const char *format, ...);
int run(void) {return log_message(1, "%d", 42);}
""",
        mode="guest",
        flags=("--target=wasm32-unknown-unknown",),
    )
    build_guest(tmp_path / "fixture.c", tmp_path, "wasm32")
    (imp,) = read_imports(tmp_path / "main.wasm")
    assert imp["params"] == ["i32"] * 3
    fn, _ = find_candidates(imp, [facts])[0]
    assert fn["params"][-1]["kind"] == "pointer"
    assert check_lowering(fn, imp) == []
    assert check_lowering(fn, dict(imp, params=["i32"] * 2))


def test_duplicate_imports_compare_semantic_types_and_report_conflicts():
    from utils.checks.guest import resolve_declaration, declaration_message

    first = {
        "name": "raw_a",
        "location": "a.c:1",
        "module": "api",
        "field": "f",
        "params": [{"kind": "int", "size": 4, "align": 4, "signed": True, "spelling": "int"}],
        "result": {"kind": "void"},
        "variadic": False,
    }
    second = copy.deepcopy(first)
    second.update(name="raw_b", location="b.c:4")
    second["params"][0]["spelling"] = "int32_t"
    candidates = [(first, {"records": []}), (second, {"records": []})]
    assert resolve_declaration(candidates)[0] is first
    second["params"][0]["size"] = 8
    assert resolve_declaration(candidates) == (None, None)
    assert "a.c:1" in declaration_message(candidates)
    assert "b.c:4" in declaration_message(candidates)


def test_record_declarations_ignore_source_identity_but_keep_fields_and_layout():
    from utils.checks.guest import resolve_declaration

    fn = {
        "params": [{"kind": "pointer", "size": 4, "pointee": {"kind": "record", "record": "a"}}],
        "result": {"kind": "void"},
    }
    rec = {
        "id": "a",
        "location": "header.h:1",
        "name": "Data",
        "size": 4,
        "align": 4,
        "fields": [{"name": "x", "offset": 0, "type": {"kind": "int", "size": 4, "signed": False}}],
    }
    other = copy.deepcopy(fn)
    other["params"][0]["pointee"]["record"] = "b"
    rec2 = copy.deepcopy(rec)
    rec2.update(id="b", location="copy.h:1")
    pairs = [(fn, {"records": [rec]}), (other, {"records": [rec2]})]
    assert resolve_declaration(pairs)[0] is fn
    rec2["fields"][0]["name"] = "y"
    assert resolve_declaration(pairs) == (None, None)
    rec2["fields"][0]["name"] = "x"
    rec2["fields"][0]["offset"] = 1
    assert resolve_declaration(pairs) == (None, None)


def test_libc_import_does_not_block_shared_record_layout(tmp_path):
    from .cli_helpers import build_native, invoke

    (tmp_path / "shared.h").write_text("typedef struct Data { unsigned value; } Data;\n")
    (tmp_path / "native.c").write_text('#include "shared.h"\n')
    (tmp_path / "guest.c").write_text("""
#include <stdlib.h>
#include "shared.h"
extern int send(Data *);
int run(void) { Data *p = calloc(1, sizeof(Data)); return send(p); }
""")
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32-wasi", "-O1")
    build_native(tmp_path)
    result = invoke(tmp_path, "layout")
    assert result["exit_code"] == 0, result
    assert result["coverage"]["records_checked"] == 1
    imp = next(i for i in result["imports"] if i["field"] == "calloc")
    assert imp["status"] == "skipped"
