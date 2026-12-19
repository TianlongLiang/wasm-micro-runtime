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


@pytest.mark.parametrize(
    "use",
    [
        "return raw((unsigned)&value);",
        "typed((Payload *)&value); return raw((unsigned)&value);",
        "int (*callback)(unsigned)=raw; return callback((unsigned)&value);",
        "int (*callback)(unsigned)=&raw; return callback((unsigned)&value);",
    ],
)
def test_raw_import_bypass_cannot_borrow_a_typed_facade(tmp_path, use):
    from utils.checks.guest import find_candidates

    source = """
typedef struct {unsigned a,b;} Payload;
__attribute__((import_module("env"),import_name("read"))) extern int raw(unsigned);
static inline int typed(Payload *p) {return raw((unsigned)p);}
int run(void) {unsigned value=7; USE}
"""
    facts = extract(tmp_path, source.replace("USE", use), mode="guest", flags=("--target=wasm32",))
    candidates = find_candidates({"module": "env", "field": "read"}, [facts])
    assert candidates
    assert all(fn["name"] == "raw" and fn.get("raw_import") for fn, unit in candidates)


def test_global_raw_import_callback_cannot_borrow_facade(tmp_path):
    from utils.checks.guest import find_candidates

    facts = extract(
        tmp_path,
        """
typedef struct {unsigned a,b;} Payload;
__attribute__((import_module("env"),import_name("read"))) extern int raw(unsigned);
static inline int typed(Payload *p) {return raw((unsigned)p);}
int (*callback)(unsigned)=raw;
int run(void) {unsigned value=7; return callback((unsigned)&value);}
""",
        mode="guest",
        flags=("--target=wasm32",),
    )
    assert find_candidates({"module": "env", "field": "read"}, [facts])[0][0]["name"] == "raw"


def test_typed_facade_survives_unrelated_scalar_import(tmp_path):
    from utils.checks.guest import find_candidates

    facts = extract(
        tmp_path,
        """
typedef struct {unsigned a,b;} Payload;
__attribute__((import_module("env"),import_name("read"))) extern int raw(unsigned);
__attribute__((import_module("env"),import_name("scalar"))) extern int scalar(unsigned);
static inline int typed(Payload *p) {return raw((unsigned)p);}
int run(void) {Payload p={0}; return typed(&p)+scalar(1);}
""",
        mode="guest",
        flags=("--target=wasm32",),
    )
    assert find_candidates({"module": "env", "field": "read"}, [facts])[0][0]["name"] == "typed"
    assert find_candidates({"module": "env", "field": "scalar"}, [facts])[0][0]["name"] == "scalar"


def test_raw_bypass_in_another_guest_unit_is_incomplete(tmp_path):
    from utils.checks.guest import find_candidates

    declaration = (
        '__attribute__((import_module("env"),import_name("read"))) extern int raw(unsigned);'
    )
    a = tmp_path / "a"
    a.mkdir()
    b = tmp_path / "b"
    b.mkdir()
    facade = extract(
        a,
        "typedef struct {unsigned a,b;} Payload;"
        + declaration
        + "static inline int typed(Payload*p){return raw((unsigned)p);}"
        "int app(void){Payload p={0};return typed(&p);}",
        mode="guest",
        flags=("--target=wasm32",),
    )
    bypass = extract(
        b,
        declaration + "int other(void){unsigned p=0;return raw((unsigned)&p);}",
        mode="guest",
        flags=("--target=wasm32",),
    )
    assert all(
        fn["name"] == "raw"
        for fn, _ in find_candidates({"module": "env", "field": "read"}, [facade, bypass])
    )


def test_ordinary_typed_import_declaration_remains_available(tmp_path):
    from utils.checks.guest import find_candidates

    facts = extract(
        tmp_path,
        "typedef struct {unsigned a,b;} Payload;"
        '__attribute__((import_module("env"),import_name("read"))) extern int read(Payload*);'
        "int run(void){Payload p={0};return read(&p);}",
        mode="guest",
        flags=("--target=wasm32",),
    )
    fn, _ = find_candidates({"module": "env", "field": "read"}, [facts])[0]
    assert fn["params"][0]["pointee"]["kind"] == "record"


def test_linked_raw_bypass_cannot_verify_an_unused_facade(tmp_path):
    from .cli_helpers import build_native, invoke

    source = tmp_path / "guest.c"
    source.write_text("""
typedef struct {unsigned a,b;} Payload;
__attribute__((import_module("env"),import_name("read"))) extern int raw(unsigned);
static inline int typed(Payload*p){return raw((unsigned)p);}
int run(void){unsigned value=7;return raw((unsigned)&value);}
""")
    (tmp_path / "native.c").write_text("""
typedef void *wasm_exec_env_t;
typedef struct {unsigned a,b;} Payload;
typedef struct NativeSymbol {const char *symbol;void *func_ptr;const char *signature;void *attachment;} NativeSymbol;
int read_native(wasm_exec_env_t env,Payload *p){return p->b;}
static NativeSymbol symbols[]={{"read",read_native,"(*)i",0}};
extern int wasm_runtime_register_natives(const char*,NativeSymbol*,unsigned);
void install(void){wasm_runtime_register_natives("env",symbols,1);}
""")
    build_guest(source, tmp_path, "wasm32")
    build_native(tmp_path, compiler="clang")
    report = invoke(tmp_path)
    assert report["exit_code"] == 2
    assert not report["imports"][0]["records"]
    assert any(
        f["code"] == "MEMORY_ROLE" and "bypasses" in f["message"] for f in report["findings"]
    )


@pytest.mark.parametrize("discard", ["", "(void)"])
@pytest.mark.parametrize("result", ["int", "long long"])
def test_discarded_import_result_still_uses_linked_abi(tmp_path, discard, result):
    from .cli_helpers import build_native, invoke

    guest = tmp_path / "guest.c"
    guest.write_text(f"""
struct Data {{ int value; }};
__attribute__((import_module("env"), import_name("send")))
extern {result} raw(unsigned);
static void send(struct Data *p) {{ {discard}raw((unsigned)p); }}
int run(void) {{ struct Data d = {{1}}; send(&d); return 0; }}
""")
    (tmp_path / "native.c").write_text("""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {const char *symbol; void *func_ptr;
    const char *signature; void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
struct Data { int value; };
static int wrap(wasm_exec_env_t env, struct Data *p) { return p->value; }
static NativeSymbol table[] = {{"send", wrap, "(*)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""")
    build_guest(guest, tmp_path, "wasm32")
    build_native(tmp_path)
    report = invoke(tmp_path)
    assert report["coverage"]["records_checked"] == 1
    assert report["exit_code"] == (0 if result == "int" else 1), report
    assert [f["code"] for f in report["findings"]] == ([] if result == "int" else ["IMPORT_TYPE"])
    assert invoke(tmp_path, "layout")["exit_code"] == 0


def test_discarding_a_changed_call_does_not_prove_forwarding(tmp_path):
    facts = extract(tmp_path, """
__attribute__((import_module("env"), import_name("send"))) extern int raw(unsigned);
void send(int *p) { (void)raw((unsigned)p + 1); }
""", mode="guest", flags=("--target=wasm32",))
    wrapper = next(f for f in facts["functions"] if f["name"] == "send")
    assert "forwarding_import" not in wrapper


def test_void_facades_cannot_hide_conflicting_raw_results(tmp_path):
    from utils.checks.guest import find_candidates, resolve_declaration

    units = []
    for result in ("int", "long long"):
        directory = tmp_path / result
        directory.mkdir()
        units.append(extract(directory, f"""
__attribute__((import_module("env"), import_name("send"))) extern {result} raw(unsigned);
void send(int *p) {{ raw((unsigned)p); }}
""", mode="guest", flags=("--target=wasm32",)))
    candidates = find_candidates({"module": "env", "field": "send"}, units)
    assert len(candidates) == 2
    assert resolve_declaration(candidates) == (None, None)


@pytest.mark.parametrize("use", [
    "(void)sizeof(raw(0));",
    "(void)_Generic(1, int: 0, default: raw(0));",
    "(void)__builtin_choose_expr(1, 0, raw(0));",
])
def test_unevaluated_guest_call_does_not_bypass_a_typed_facade(tmp_path, use):
    from utils.checks.guest import find_candidates

    source = """
typedef struct { unsigned value; } Payload;
__attribute__((import_name("read"))) extern int raw(unsigned);
static int typed(Payload *p) { return raw((unsigned)p); }
int run(void) { Payload p = {1}; USE return typed(&p); }
"""
    facts = extract(tmp_path, source.replace("USE", use), mode="guest", flags=("--target=wasm32",))
    candidates = find_candidates({"module": "env", "field": "read"}, [facts])
    assert [fn["name"] for fn, _ in candidates] == ["typed"]


@pytest.mark.parametrize("module,field", [
    ("env", "label"),
    ("svc", "label"),
    ("svc", "explicit"),
])
@pytest.mark.parametrize("mode", ["direct", "facade", "bypass"])
def test_guest_assembly_label_selects_linked_name(tmp_path, module, field, mode):
    from .cli_helpers import build_native, invoke

    attrs = "" if module == "env" else '__attribute__((import_module("svc")))'
    if field == "explicit":
        attrs += '__attribute__((import_name("explicit")))'
    argument = "struct Data *" if mode == "direct" else "unsigned"
    facade = "" if mode == "direct" else (
        "static int typed(struct Data *p) { return source_name((unsigned)p); }"
    )
    call = {"direct": "source_name(&d)", "facade": "typed(&d)",
            "bypass": "source_name((unsigned)&d)"}[mode]
    source = tmp_path / "guest.c"
    source.write_text(f"""
struct Data {{ int value; }};
extern int source_name({argument}) __asm__("label") {attrs};
{facade}
int run(void) {{ struct Data d = {{1}}; return {call}; }}
""")
    (tmp_path / "native.c").write_text(f"""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {{const char *symbol; void *func_ptr;
    const char *signature; void *attachment;}} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
struct Data {{ int value; }};
static int wrap(wasm_exec_env_t env, struct Data *p) {{ return p->value; }}
static NativeSymbol table[] = {{{{"{field}", wrap, "(*)i", 0}}}};
void install(void) {{ wasm_runtime_register_natives("{module}", table, 1); }}
""")
    build_guest(source, tmp_path, "wasm32")
    build_native(tmp_path)
    report = invoke(tmp_path)
    imp, = report["imports"]
    assert (imp["module"], imp["field"]) == (module, field)
    if mode == "bypass":
        assert report["exit_code"] == 2
        assert [f["code"] for f in report["findings"]] == ["MEMORY_ROLE"]
    else:
        assert report["exit_code"] == 0, report
        assert report["coverage"]["records_checked"] == 1
        assert invoke(tmp_path, "layout")["exit_code"] == 0
