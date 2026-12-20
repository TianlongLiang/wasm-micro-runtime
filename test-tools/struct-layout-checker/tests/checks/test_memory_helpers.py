"""Memory roles observed through uniquely resolved validation helpers."""

import pytest

from utils.checks.bindings import providers
from utils.checks.implementation import check_memory

from ..ast_helpers import NATIVE_SYMBOLS, extract
from .helpers import BODY, memory, pointer, scalar

HEADER = """
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {
 const char *symbol; void *func_ptr; const char *signature; void *attachment;
} NativeSymbol;
extern int wasm_runtime_validate_native_addr(void *, void *, unsigned);
extern int validate(void *, void *, unsigned);
"""
WRAPPER = (
    HEADER
    + """
static int clear(void *env, void *data, unsigned n) {
    if (!validate(env, data, n)) return -1;
    return 0;
}
static NativeSymbol api[] = {{"clear", clear, "(*i)i", 0}};
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
void init(void) { wasm_runtime_register_natives("env", api, 1); }
"""
)
HELPER = (
    HEADER
    + """
int validate(void *env, void *data, unsigned n) {
 return env && data && wasm_runtime_validate_native_addr(env, data, n);
}
"""
)


def units(tmp_path, helper=HELPER):
    wrapper = tmp_path / "wrapper"
    wrapper.mkdir()
    callee = tmp_path / "helper"
    callee.mkdir()
    return [extract(wrapper, WRAPPER), extract(callee, helper)]


def test_cross_file_buffer_validator_supplies_memory_role(tmp_path):
    rows, findings = providers(units(tmp_path), implementation=True)
    assert not findings
    (row,) = rows
    assert {"kind": "buffer", "param": 0, "length_param": 1, "units": "bytes"} in row["function"][
        "memory_evidence"
    ]
    guest = {"params": [pointer({"kind": "void"}), scalar()]}
    assert check_memory(row, guest, row["unit"], {"records": []})[0] == []


@pytest.mark.parametrize(
    "helper",
    [
        HEADER + "int validate(void *env, void *data, unsigned n) { return 1; }",
        HELPER.replace("extern int validate(void *, void *, unsigned);", "").replace(
            "int validate(", "static int validate("
        ),
        HELPER.replace("data, n);", "(char *)data + 1, n);"),
    ],
)
def test_unresolved_or_transformed_helper_cannot_supply_role(tmp_path, helper):
    (row,) = providers(units(tmp_path, helper), implementation=True)[0]
    guest = {"params": [pointer({"kind": "void"}), scalar()]}
    assert check_memory(row, guest, row["unit"], {"records": []})[0]


def test_duplicate_external_helper_definitions_are_ambiguous(tmp_path):
    items = units(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    items.append(extract(other, HELPER))
    (row,) = providers(items, implementation=True)[0]
    assert not any(e.get("kind") == "buffer" for e in row["function"]["memory_evidence"])


def test_shared_heap_malloc_provides_application_offset(tmp_path):
    facts = extract(
        tmp_path,
        """
extern unsigned long long wasm_runtime_shared_heap_malloc(void *, unsigned long long, void **);
unsigned allocate(void *env, unsigned size) {
 return (unsigned)wasm_runtime_shared_heap_malloc(env, size, (void **)0);
}
""",
    )
    fn = next(f for f in facts["functions"] if f["name"] == "allocate")
    assert {"kind": "result_offset"} in fn["memory_evidence"]


def test_shared_heap_result_arithmetic_is_not_an_offset_conversion(tmp_path):
    facts = extract(
        tmp_path,
        """
extern unsigned long long wasm_runtime_shared_heap_malloc(void *, unsigned long long, void **);
unsigned allocate(void *env, unsigned size) {
 return (unsigned)wasm_runtime_shared_heap_malloc(env, size, (void **)0) + 1;
}
""",
    )
    fn = next(f for f in facts["functions"] if f["name"] == "allocate")
    assert {"kind": "result_offset"} not in fn["memory_evidence"]


def test_same_file_static_helper_maps_reordered_arguments(tmp_path):
    helper = (
        HEADER.replace("extern int validate(void *, void *, unsigned);", "")
        + """
static int check(void *env, unsigned length, void *bytes) {
 return wasm_runtime_validate_native_addr(env, bytes, length);
}
"""
    )
    facts = extract(
        tmp_path,
        helper
        + WRAPPER.replace(HEADER, "").replace("validate(env, data, n)", "check(env, n, data)"),
    )
    (row,) = providers([facts], implementation=True)[0]
    assert {"kind": "buffer", "param": 0, "length_param": 1, "units": "bytes"} in row["function"][
        "memory_evidence"
    ]


def test_two_helper_levels_do_not_invent_a_summary(tmp_path):
    helper = (
        HEADER
        + """
static int inner(void *env, void *data, unsigned n) {
 return wasm_runtime_validate_native_addr(env, data, n);
}
int validate(void *env, void *data, unsigned n) {
 return inner(env, data, n);
}
"""
    )
    (row,) = providers(units(tmp_path, helper), implementation=True)[0]
    assert not any(e.get("kind") == "buffer" for e in row["function"]["memory_evidence"])


def test_changed_argument_cannot_reuse_original_parameter(tmp_path):
    wrapper = WRAPPER.replace("if (!validate", "data = (char *)data + 1;\n    if (!validate")
    path = tmp_path / "wrapper"
    path.mkdir()
    helper = tmp_path / "helper"
    helper.mkdir()
    (row,) = providers([extract(path, wrapper), extract(helper, HELPER)], implementation=True)[0]
    assert not any(e.get("kind") == "buffer" for e in row["function"]["memory_evidence"])


@pytest.mark.parametrize(
    "statement",
    [
        "validate(env, data, (unsigned short)n)",
        "({ unsigned short short_n = n; validate(env, data, short_n); })",
    ],
)
def test_truncated_length_does_not_map_to_original_count(tmp_path, statement):
    wrapper = WRAPPER.replace("validate(env, data, n)", statement)
    path = tmp_path / "wrapper"
    path.mkdir()
    helper = tmp_path / "helper"
    helper.mkdir()
    (row,) = providers([extract(path, wrapper), extract(helper, HELPER)], implementation=True)[0]
    assert not any(e.get("kind") == "buffer" for e in row["function"]["memory_evidence"])


@pytest.mark.parametrize("helper_type,unverified", [("Other", True), ("Data", False)])
@pytest.mark.parametrize("separate", [False, True, "changed-layout"])
@pytest.mark.parametrize("with_env", [False, True])
def test_typed_pointer_casts_in_one_level_helpers(
    tmp_path, helper_type, unverified, separate, with_env
):
    common = (
        BODY
        + NATIVE_SYMBOLS
        + """
struct Other { long long pad; unsigned value; };
"""
    )
    helper = (
        "int helper(wasm_exec_env_t env, void *p) { return (("
        + ("struct Other" if helper_type == "Other" else "Data")
        + " *)p)->value; }"
    )
    wrapper = """
extern int helper(wasm_exec_env_t, void *);
int wrapper(wasm_exec_env_t env, Data *data) { return helper(env,data); }
static NativeSymbol symbols[]={{"api",wrapper,"(*)i",0}};
void install(void) {wasm_runtime_register_natives("env",symbols,1);}
"""
    if not with_env:
        helper = helper.replace("helper(wasm_exec_env_t env, ", "helper(")
        wrapper = wrapper.replace("helper(wasm_exec_env_t, ", "helper(").replace(
            "helper(env,", "helper("
        )
    if separate:
        header = tmp_path / "shared.h"
        header.write_text(common.replace("unsigned value;", "VALUE_TYPE value;"))
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir()
        b.mkdir()
        helper_type_flag = "long long" if separate == "changed-layout" else "unsigned"
        units = [
            extract(
                a, '#include "../shared.h"\n' + helper, flags=("-DVALUE_TYPE=" + helper_type_flag,)
            ),
            extract(b, '#include "../shared.h"\n' + wrapper, flags=("-DVALUE_TYPE=unsigned",)),
        ]
        unverified |= separate == "changed-layout"
    else:
        units = [extract(tmp_path, common + helper + wrapper)]
    rows, issues = providers(units, implementation=True)
    assert not issues
    evidence = rows[0]["function"]["memory_evidence"]
    assert any(e.get("kind") == "typed_reinterpretation" for e in evidence) == unverified


@pytest.mark.parametrize("declared", ["char", "void"])
def test_erased_helper_read_cannot_hide_behind_byte_count(tmp_path, declared):
    text = (
        BODY
        + NATIVE_SYMBOLS
        + """
static int read_word(void *p) { return *(int *)p; }
int wrapper(wasm_exec_env_t env, TYPE *p, unsigned n) { return read_word(p); }
static NativeSymbol table[] = {{"api", wrapper, "(*~)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""".replace("TYPE", declared)
    )
    rows, errors = providers([extract(tmp_path, text)], implementation=True)
    assert not errors
    guest = {"params": [pointer(dict(scalar(), size=1, align=1)), scalar()]}
    findings, _ = memory(rows[0], guest, {}, {})
    assert any(f["status"] == "unverified" and f["code"] == "MEMORY_ROLE" for f in findings)


@pytest.mark.parametrize("separate", [False, True])
@pytest.mark.parametrize("parameter", ["Data", "void"])
@pytest.mark.parametrize("read_as", ["Data", "struct Other"])
def test_typed_access_in_deeper_helpers(tmp_path, separate, parameter, read_as):
    header = tmp_path / "shared.h"
    header.write_text(
        BODY
        + NATIVE_SYMBOLS
        + """
struct Other { long long pad; unsigned value; };
"""
        + f"int wasm_runtime_demo({parameter} *p);"
    )
    helper = f"int wasm_runtime_demo({parameter} *p) {{ return (({read_as} *)p)->value; }}"
    caller = f"""
static int middle({parameter} *p) {{ return wasm_runtime_demo(p); }}
static int forward(Data *a, Data *b) {{ return a->value + middle(b); }}
int wrap(wasm_exec_env_t env, Data *first, Data *second) {{ return forward(second, first); }}
static NativeSymbol table[] = {{{{"api", wrap, "(**)i", 0}}}};
void install(void) {{ wasm_runtime_register_natives("env", table, 1); }}
"""
    if separate:
        subdir = tmp_path / "subdir"
        subdir.mkdir()
        units = [
            extract(subdir, '#include "../shared.h"\n' + helper),
            extract(tmp_path, '#include "shared.h"\n' + caller),
        ]
    else:
        units = [extract(tmp_path, '#include "shared.h"\n' + helper + caller)]
    rows, issues = providers(units, implementation=True)
    assert not issues
    observed = rows[0]["function"]["memory_evidence"]
    changed = [e["param"] for e in observed if e["kind"] == "typed_reinterpretation"]
    assert changed == ([0] if read_as == "struct Other" else [])


@pytest.mark.parametrize("read_as", ["Data", "struct Other"])
def test_recursive_helpers_revisit_only_new_parameter_bindings(tmp_path, read_as):
    unit = extract(
        tmp_path,
        BODY
        + NATIVE_SYMBOLS
        + """
struct Other { long long pad; unsigned value; };
static int walk(void *a, void *b, unsigned depth) {
    if (depth) return walk(b, a, depth - 1);
    return ((READ_AS *)a)->value;
}
static int wrap(wasm_exec_env_t env, Data *p, Data *q, unsigned n) { return walk(p, q, n); }
static NativeSymbol table[] = {{"api", wrap, "(**i)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""".replace("READ_AS", read_as),
    )
    rows, issues = providers([unit], implementation=True)
    assert not issues
    observed = rows[0]["function"]["memory_evidence"]
    changed = sorted(e["param"] for e in observed if e["kind"] == "typed_reinterpretation")
    assert changed == ([0, 1] if read_as == "struct Other" else [])


@pytest.mark.parametrize("element", ["unsigned", "long long"])
@pytest.mark.parametrize("erased", [False, True])
def test_helper_definition_can_use_a_different_record_layout_without_a_cast(
    tmp_path, element, erased
):
    (tmp_path / "shared.h").write_text("""
typedef struct Data { ELEMENT value; } Data;
int read_data(Data *p);
""")
    subdir = tmp_path / "reader"
    subdir.mkdir()
    reader = extract(
        subdir,
        '#include "../shared.h"\nint read_data(Data *p) { return p->value; }',
        flags=("-DELEMENT=" + element,),
    )
    caller = extract(
        tmp_path,
        NATIVE_SYMBOLS
        + """
#include "shared.h"
typedef void *wasm_exec_env_t;
static int middle(Data *p) { return read_data(p); }
static int wrap(wasm_exec_env_t env, Data *p) { return middle(p); }
static NativeSymbol table[] = {{"api", wrap, "(*)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""",
        flags=("-DELEMENT=unsigned",),
    )
    if erased:
        source = (
            (tmp_path / "fixture.c")
            .read_text()
            .replace(
                "wrap(wasm_exec_env_t env, Data *p) { return middle(p); }",
                "wrap(wasm_exec_env_t env, void *p) { return middle((Data *)p); }",
            )
        )
        caller = extract(tmp_path, source, flags=("-DELEMENT=unsigned",))
    rows, issues = providers([caller, reader], implementation=True)
    assert not issues
    observed = rows[0]["function"]["memory_evidence"]
    assert ({"kind": "typed_reinterpretation", "param": 0} in observed) == (element != "unsigned")


@pytest.mark.parametrize(
    "argument", ["data", "(void *)data", "(unsigned long)data", "*(unsigned *)data"]
)
def test_validator_pointer_logging_keeps_only_value_uses(tmp_path, argument):
    helper = HELPER.replace(
        "int validate(void *env, void *data, unsigned n) {",
        'extern void demo_log(const char *, ...);\nint validate(void *env, void *data, unsigned n) {\n demo_log("pointer %p", '
        + argument
        + ");",
    )
    (row,) = providers(units(tmp_path, helper), implementation=True)[0]
    buffers = [e for e in row["function"]["memory_evidence"] if e.get("kind") == "buffer"]
    assert buffers
    assert bool(buffers[0].get("pointee_uses")) == (argument == "*(unsigned *)data")
    if argument == "*(unsigned *)data":
        assert "fixture.c:" in buffers[0]["access_location"]


@pytest.mark.parametrize("copy", ["memcpy", "memmove", "__builtin_memcpy", "__builtin_memmove"])
@pytest.mark.parametrize("destination", ["Data", "struct Other"])
def test_byte_copy_preserves_destination_type_evidence(tmp_path, copy, destination):
    facts = extract(
        tmp_path,
        BODY
        + "struct Other { unsigned short value, flags; };\n"
        + "extern void *memcpy(void *, const void *, __SIZE_TYPE__);\nextern void *memmove(void *, const void *, __SIZE_TYPE__);\n"
        + "int wrap(wasm_exec_env_t env, Data *p) { "
        + destination
        + " out; "
        + copy
        + "(&out, p, sizeof(out)); return out.value; }",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrap")
    copied = [e for e in wrapper["memory_evidence"] if e.get("copy")]
    assert bool(copied) == (destination != "Data")
    assert all(e["kind"] == "record_cast" and e["copy_complete"] for e in copied)
    assert all(e["native_type"]["spelling"] == destination for e in copied)


@pytest.mark.parametrize("source", ["p", "(void *)p", "raw"])
@pytest.mark.parametrize("destination", ["&out", "target"])
def test_byte_copy_follows_typed_pointer_aliases(tmp_path, source, destination):
    facts = extract(
        tmp_path,
        BODY
        + "struct Other { unsigned short value, flags; };\n"
        + "extern void *memcpy(void *, const void *, __SIZE_TYPE__);\n"
        + "int wrap(wasm_exec_env_t env, Data *p) { struct Other out; void *target=&out; void *raw=p; memcpy("
        + destination
        + ","
        + source
        + ",sizeof(out)); return out.value; }",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrap")
    copied = [e for e in wrapper["memory_evidence"] if e.get("copy")]
    assert copied and all(e["kind"] == "record_cast" for e in copied)
    assert all(e["native_type"]["spelling"] == "struct Other" for e in copied)


def test_copy_destination_explicit_cast_is_a_typed_access(tmp_path):
    facts = extract(
        tmp_path,
        BODY
        + "struct Other { unsigned short value, flags; };\n"
        + "extern void *memcpy(void *, const void *, __SIZE_TYPE__);\n"
        + "int wrap(wasm_exec_env_t env, Data *p) { Data out; memcpy((struct Other *)&out,p,sizeof(out)); return out.value; }",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrap")
    copied = [e for e in wrapper["memory_evidence"] if e.get("copy")]
    assert copied and all(e["kind"] == "record_cast" for e in copied)
    assert all(e["native_type"]["spelling"] == "struct Other" for e in copied)


def test_unresolved_validator_names_helper_and_unsafe_reference(tmp_path):
    facts = extract(
        tmp_path,
        HEADER
        + "typedef struct Data { unsigned value; } Data;\n"
        + "int validate(void *env, void *data, unsigned n) { return wasm_runtime_validate_native_addr(env,data,n) && *(unsigned *)data; }\n"
        + "static int wrap(void *env,void *data) { Data *p=data; if (!validate(env,data,sizeof(*p))) return 0; return p->value; }\n"
        + "extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);\n"
        + 'static NativeSymbol table[]={{"api",wrap,"(*)i",0}}; void install(void) { wasm_runtime_register_natives("env",table,1); }',
    )
    rows, errors = providers([facts], implementation=True)
    assert not errors
    record = next(r for r in facts["records"] if r["name"] == "Data")
    guest = {
        "params": [pointer({"kind": "record", "record": record["id"], "size": record["size"]})]
    }
    issues, _ = check_memory(rows[0], guest, facts, facts)
    assert any(
        f["code"] == "MEMORY_ROLE" and "validate" in f["message"] and "fixture.c:" in f["message"]
        for f in issues
    )


@pytest.mark.parametrize("erased", [False, True])
@pytest.mark.parametrize("layout", ["same", "different", "discovery-difference", "probe-error"])
def test_helper_record_checks_use_batched_build_compiler_layouts(
    tmp_path, monkeypatch, erased, layout
):
    from utils.compiler import batches
    from utils.compiler.commands import Command

    (tmp_path / "shared.h").write_text(
        "typedef struct Data { char tag; unsigned value; } Data; int read_data(Data *p);\n"
    )
    subdir = tmp_path / "helper"
    subdir.mkdir()
    helper = extract(subdir, '#include "../shared.h"\nint read_data(Data *p) { return p->value; }')
    caller = extract(
        tmp_path,
        NATIVE_SYMBOLS
        + '#include "shared.h"\nstatic int wrap(void *env, TYPE *p) { return read_data((Data *)p); }\n'.replace(
            "TYPE", "void" if erased else "Data"
        )
        + 'static NativeSymbol table[]={{"api",wrap,"(*)i",0}}; void install(void) { wasm_runtime_register_natives("env",table,1); }',
        flags=("-fpack-struct=1",) if layout == "discovery-difference" else (),
    )
    # Discovery sees identical layouts. The real build driver applies packing
    # only when it compiles the helper's disposable measurement object.
    driver = tmp_path / "compiler"
    driver.write_text(
        "#!/bin/sh\nexec gcc " + ("-fpack-struct=1 " if layout == "different" else "") + '"$@"\n'
    )
    driver.chmod(0o755)
    caller["_command"] = Command("gcc", tmp_path / "fixture.c", [], tmp_path)
    helper["_command"] = Command(
        str(driver),
        subdir / "fixture.c",
        ["-finvalid-measurement"] if layout == "probe-error" else [],
        subdir,
    )
    rows, errors = providers([caller, helper], implementation=True)
    assert not errors
    function = rows[0]["function"]
    marker = {"kind": "typed_reinterpretation", "param": 0}
    assert marker not in function["memory_evidence"]
    calls = []
    original = batches.measure_records

    def count_batch(unit, keys, command):
        calls.append(unit["source"])
        return original(unit, keys, command)

    monkeypatch.setattr(batches, "measure_records", count_batch)
    measured = batches.Measurements(
        [(function, caller), (function, caller)], native=True, implementation=True
    )
    assert (marker in function["memory_evidence"]) == (layout in ("different", "probe-error"))
    assert sorted(calls) == sorted([caller["source"], helper["source"]])
    assert next(r for r in caller["records"] if r["name"] == "Data")["size"] == (
        5 if layout == "discovery-difference" else 8
    )
    record = next(r for r in measured.unit(helper)["records"] if r["name"] == "Data")
    if layout == "different":
        assert record["size"] == 5
    elif layout == "probe-error":
        assert "probe_error" in record
    assert function["memory_evidence"].count(marker) <= 1


@pytest.mark.parametrize("packed", [False, True])
def test_unresolved_record_fallback_is_compiler_measured(tmp_path, packed):
    from utils.compiler.batches import Measurements
    from utils.compiler.commands import Command

    facts = extract(
        tmp_path,
        NATIVE_SYMBOLS
        + "typedef struct Data { char tag; unsigned value; } Data;\nextern void consume(void *);\n"
        + "static int wrap(void *env,void *data) { Data *p=data; consume(p); return p->value; }\n"
        + 'static NativeSymbol table[]={{"api",wrap,"(*)i",0}}; void install(void) { wasm_runtime_register_natives("env",table,1); }',
    )
    facts["_command"] = Command(
        "gcc", tmp_path / "fixture.c", ["-fpack-struct=1"] if packed else [], tmp_path
    )
    rows, errors = providers([facts], implementation=True)
    assert not errors
    function = rows[0]["function"]
    assert any(
        e.get("kind") == "unresolved_cast" and e.get("native_type")
        for e in function["memory_evidence"]
    )
    record = next(r for r in facts["records"] if r["name"] == "Data")
    measured = Measurements([(function, facts)], native=True, implementation=True)
    assert measured.count == 1
    guest = {
        "params": [pointer({"kind": "record", "record": record["id"], "size": record["size"]})]
    }
    issues, _ = check_memory(rows[0], guest, measured.unit(facts), facts)
    assert any(f["code"] == "MEMORY_ROLE" for f in issues)
    assert any(f["code"] == "LAYOUT" and f["status"] == "mismatch" for f in issues) == packed
