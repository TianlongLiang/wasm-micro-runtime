"""Memory roles observed through uniquely resolved validation helpers."""

import pytest

from utils.checks.bindings import providers
from utils.checks.contracts import check_memory

from ..ast_helpers import extract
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
    rows, findings = providers(units(tmp_path))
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
    (row,) = providers(units(tmp_path, helper))[0]
    guest = {"params": [pointer({"kind": "void"}), scalar()]}
    assert check_memory(row, guest, row["unit"], {"records": []})[0]


def test_duplicate_external_helper_definitions_are_ambiguous(tmp_path):
    items = units(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    items.append(extract(other, HELPER))
    (row,) = providers(items)[0]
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
    (row,) = providers([facts])[0]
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
    (row,) = providers(units(tmp_path, helper))[0]
    assert not any(e.get("kind") == "buffer" for e in row["function"]["memory_evidence"])


def test_changed_argument_cannot_reuse_original_parameter(tmp_path):
    wrapper = WRAPPER.replace("if (!validate", "data = (char *)data + 1;\n    if (!validate")
    path = tmp_path / "wrapper"
    path.mkdir()
    helper = tmp_path / "helper"
    helper.mkdir()
    (row,) = providers([extract(path, wrapper), extract(helper, HELPER)])[0]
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
    (row,) = providers([extract(path, wrapper), extract(helper, HELPER)])[0]
    assert not any(e.get("kind") == "buffer" for e in row["function"]["memory_evidence"])


@pytest.mark.parametrize("helper_type,unverified", [("Other", True), ("Data", False)])
@pytest.mark.parametrize("separate", [False, True, "changed-layout"])
@pytest.mark.parametrize("with_env", [False, True])
def test_typed_pointer_casts_in_one_level_helpers(
    tmp_path, helper_type, unverified, separate, with_env
):
    common = (
        BODY
        + """
struct Other { long long pad; unsigned value; };
typedef struct NativeSymbol {const char *symbol;void *func_ptr;const char *signature;void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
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
    rows, issues = providers(units)
    assert not issues
    evidence = rows[0]["function"]["memory_evidence"]
    assert any(e.get("kind") == "typed_reinterpretation" for e in evidence) == unverified


@pytest.mark.parametrize("declared", ["char", "void"])
def test_erased_helper_read_cannot_hide_behind_byte_count(tmp_path, declared):
    text = (
        BODY
        + """
typedef struct NativeSymbol { const char *symbol; void *func_ptr;
    const char *signature; void *attachment; } NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static int read_word(void *p) { return *(int *)p; }
int wrapper(wasm_exec_env_t env, TYPE *p, unsigned n) { return read_word(p); }
static NativeSymbol table[] = {{"api", wrapper, "(*~)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""".replace("TYPE", declared)
    )
    rows, errors = providers([extract(tmp_path, text)])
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
        + """
struct Other { long long pad; unsigned value; };
typedef struct NativeSymbol {const char *symbol;void *func_ptr;
    const char *signature;void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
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
    rows, issues = providers(units)
    assert not issues
    observed = rows[0]["function"]["memory_evidence"]
    changed = [e["param"] for e in observed if e["kind"] == "typed_reinterpretation"]
    assert changed == ([0] if read_as == "struct Other" else [])


@pytest.mark.parametrize("read_as", ["Data", "struct Other"])
def test_recursive_helpers_revisit_only_new_parameter_bindings(tmp_path, read_as):
    unit = extract(
        tmp_path,
        BODY
        + """
struct Other { long long pad; unsigned value; };
typedef struct NativeSymbol {const char *symbol;void *func_ptr;
    const char *signature;void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
static int walk(void *a, void *b, unsigned depth) {
    if (depth) return walk(b, a, depth - 1);
    return ((READ_AS *)a)->value;
}
static int wrap(wasm_exec_env_t env, Data *p, Data *q, unsigned n) { return walk(p, q, n); }
static NativeSymbol table[] = {{"api", wrap, "(**i)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""".replace("READ_AS", read_as),
    )
    rows, issues = providers([unit])
    assert not issues
    observed = rows[0]["function"]["memory_evidence"]
    changed = sorted(e["param"] for e in observed if e["kind"] == "typed_reinterpretation")
    assert changed == ([0, 1] if read_as == "struct Other" else [])


@pytest.mark.parametrize("element", ["unsigned", "long long"])
def test_helper_definition_can_use_a_different_record_layout_without_a_cast(tmp_path, element):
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
        """
#include "shared.h"
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {const char *symbol;void *func_ptr;
    const char *signature;void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *,NativeSymbol *,unsigned);
static int middle(Data *p) { return read_data(p); }
static int wrap(wasm_exec_env_t env, Data *p) { return middle(p); }
static NativeSymbol table[] = {{"api", wrap, "(*)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""",
        flags=("-DELEMENT=unsigned",),
    )
    rows, issues = providers([caller, reader])
    assert not issues
    observed = rows[0]["function"]["memory_evidence"]
    assert ({"kind": "typed_reinterpretation", "param": 0} in observed) == (element != "unsigned")
