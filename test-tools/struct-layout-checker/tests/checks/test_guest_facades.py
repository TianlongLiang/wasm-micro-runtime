"""Check typed forwarding to imported guest functions."""

import copy

import pytest

from utils.checks.guest import declaration_message, find_candidates, resolve_declaration

from ..ast_helpers import extract


def test_sizeof_length_facade_retains_the_record_parameter(tmp_path):
    facts = extract(
        tmp_path,
        """
typedef struct {unsigned value;} Payload;
__attribute__((import_module("sensor"),import_name("read"))) int raw(int,unsigned);
static inline int read(Payload *p) {return raw((int)p,(unsigned)sizeof(*p));}
int run(void) {Payload p; return read(&p);}
""",
        mode="guest",
        flags=("--target=wasm32",),
    )
    fn = next(f for f in facts["functions"] if f["name"] == "read")
    assert fn.get("forwarding_import", {}).get("field") == "read"
    assert len(fn["params"]) == 2
    assert fn["params"][0]["pointee"]["kind"] == "record"


@pytest.mark.parametrize(
    "extra", ["sizeof(unsigned)", "sizeof(*p)+1", "4", "(unsigned short)sizeof(*p)"]
)
def test_unproven_length_is_not_a_facade(tmp_path, extra):
    facts = extract(
        tmp_path,
        """
typedef struct {unsigned a,b;} Payload;
__attribute__((import_module("sensor"),import_name("read"))) int raw(int,unsigned);
static inline int read(Payload *p) {return raw((int)p,EXTRA);}
int run(void) {Payload p; return read(&p);}
""".replace("EXTRA", extra),
        mode="guest",
        flags=("--target=wasm32",),
    )
    fn = next(f for f in facts["functions"] if f["name"] == "read")
    assert "forwarding_import" not in fn


@pytest.mark.parametrize("pointee", ["unsigned", "float", "unsigned [4]"])
def test_sizeof_length_facade_accepts_complete_scalar_and_array_objects(tmp_path, pointee):
    declaration = (
        "typedef " + pointee + " Value;" if "[" not in pointee else "typedef unsigned Value[4];"
    )
    facts = extract(
        tmp_path,
        declaration
        + """
__attribute__((import_module("port"), import_name("read")))
extern int raw(int ptr, int size);
static inline int read_value(const Value *p) {
    return raw((int)p, (int)sizeof(*p));
}
int run(void) { Value value = {0}; return read_value(&value); }
""",
        mode="guest",
        flags=("--target=wasm32",),
    )
    fn = next(f for f in facts["functions"] if f["name"] == "read_value")
    assert fn.get("forwarding_import", {}).get("field") == "read"
    assert len(fn["params"]) == 2


@pytest.mark.parametrize("pointee", ["void", "struct Incomplete"])
def test_sizeof_length_facade_rejects_incomplete_object_types(tmp_path, pointee):
    facts = extract(
        tmp_path,
        """
struct Incomplete;
__attribute__((import_module("port"), import_name("read")))
extern int raw(int ptr, int size);
static inline int read_value(POINTEE *p) {
    return raw((int)p, sizeof(unsigned));
}
""".replace("POINTEE", pointee),
        mode="guest",
        flags=("--target=wasm32",),
    )
    fn = next(f for f in facts["functions"] if f["name"] == "read_value")
    assert "forwarding_import" not in fn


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


def test_duplicate_imports_compare_semantic_types_and_report_conflicts():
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
    assert (
        "untyped_import_uses"
        not in find_candidates({"module": "env", "field": "read"}, [facts])[0][0]
    )
    assert find_candidates({"module": "env", "field": "scalar"}, [facts])[0][0]["name"] == "scalar"


def test_raw_bypass_in_another_guest_unit_is_incomplete(tmp_path):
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
    from utils.checks.contracts import _pointer_issue

    declaration, _ = find_candidates({"module": "env", "field": "read"}, [facade, bypass])[0]
    issue = _pointer_issue(
        {"kind": "pointer"}, {"kind": "int", "size": 4}, "*", declaration, "param[0]"
    )
    assert issue["status"] == "unverified"
    assert "other at " in issue["message"]
    assert str(b / "fixture.c") in issue["message"]
    assert "typed at " not in issue["message"]


@pytest.mark.parametrize("facade", ["", "static int typed(int *p) { return raw((unsigned)p); }"])
def test_untyped_import_diagnostic_names_the_call_and_its_location(tmp_path, facade):
    from utils.checks.contracts import _pointer_issue

    facts = extract(
        tmp_path,
        '__attribute__((import_name("read"))) extern int raw(unsigned);\n'
        + facade
        + "\nint run(void) { int value; return raw((unsigned)&value); }\n",
        mode="guest",
        flags=("--target=wasm32",),
    )
    declaration, _ = find_candidates({"module": "env", "field": "read"}, [facts])[0]
    issue = _pointer_issue(
        {"kind": "pointer"}, {"kind": "int", "size": 4}, "*", declaration, "param[0]"
    )
    assert issue["code"] == "MEMORY_ROLE"
    assert "run at " + str(tmp_path / "fixture.c") + ":3:" in issue["message"]
    assert "typed at " not in issue["message"]


def test_ordinary_typed_import_declaration_remains_available(tmp_path):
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


def test_discarding_a_changed_call_does_not_prove_forwarding(tmp_path):
    facts = extract(
        tmp_path,
        """
__attribute__((import_module("env"), import_name("send"))) extern int raw(unsigned);
void send(int *p) { (void)raw((unsigned)p + 1); }
""",
        mode="guest",
        flags=("--target=wasm32",),
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "send")
    assert "forwarding_import" not in wrapper


def test_void_facades_cannot_hide_conflicting_raw_results(tmp_path):
    units = []
    for result in ("int", "long long"):
        directory = tmp_path / result
        directory.mkdir()
        units.append(
            extract(
                directory,
                f"""
__attribute__((import_module("env"), import_name("send"))) extern {result} raw(unsigned);
void send(int *p) {{ raw((unsigned)p); }}
""",
                mode="guest",
                flags=("--target=wasm32",),
            )
        )
    candidates = find_candidates({"module": "env", "field": "send"}, units)
    assert len(candidates) == 2
    assert resolve_declaration(candidates) == (None, None)


@pytest.mark.parametrize(
    "use",
    [
        "(void)sizeof(raw(0));",
        "(void)_Generic(1, int: 0, default: raw(0));",
        "(void)__builtin_choose_expr(1, 0, raw(0));",
    ],
)
def test_unevaluated_guest_call_does_not_bypass_a_typed_facade(tmp_path, use):
    source = """
typedef struct { unsigned value; } Payload;
__attribute__((import_name("read"))) extern int raw(unsigned);
static int typed(Payload *p) { return raw((unsigned)p); }
int run(void) { Payload p = {1}; USE return typed(&p); }
"""
    facts = extract(tmp_path, source.replace("USE", use), mode="guest", flags=("--target=wasm32",))
    candidates = find_candidates({"module": "env", "field": "read"}, [facts])
    assert [fn["name"] for fn, _ in candidates] == ["typed"]
