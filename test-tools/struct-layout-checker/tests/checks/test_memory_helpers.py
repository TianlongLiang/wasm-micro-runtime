"""Memory roles observed through uniquely resolved validation helpers."""

import pytest

from utils.checks.bindings import providers
from utils.checks.contracts import check_memory
from ..ast_helpers import extract
from .helpers import pointer, scalar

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
