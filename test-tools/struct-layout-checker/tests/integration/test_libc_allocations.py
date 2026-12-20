"""Resolve libc-builtin allocation imports using their actual wrapper bodies."""

import pytest

from ..ast_helpers import extract
from .cli_helpers import build_guest, invoke


@pytest.mark.parametrize("implementation", [False, True])
def test_wasi_libc_allocations_against_linux_runtime(linux_build, tmp_path, implementation):
    guest = tmp_path / "guest.c"
    guest.write_text("""
#include <stdlib.h>
__attribute__((export_name("run"))) void run(void) {
    void *one = malloc(8);
    void *two = calloc(2, 8);
    free(one);
    free(two);
}
""")
    build_guest(guest, tmp_path, "wasm32-wasi", "-O1", "-fno-builtin")
    options = ["--implementation"] if implementation else []
    report = invoke(
        tmp_path,
        "check",
        *options,
        native_db=linux_build,
        guest_db=tmp_path / "guest_commands.json",
    )
    assert report["exit_code"] == (0 if implementation else 2), report["findings"]
    assert {i["field"] for i in report["imports"]} == {"malloc", "calloc", "free"}

    if not implementation:
        assert {i["field"]: i["status"] for i in report["imports"]} == {
            "malloc": "verified",
            "calloc": "verified",
            "free": "unverified",
        }, report
        assert all(f["code"] == "MEMORY_ROLE" for f in report["findings"])


@pytest.mark.parametrize("intermediate", ["float", "unsigned _BitInt(17)", "unsigned short"])
def test_returned_address_must_preserve_all_offset_bits(tmp_path, intermediate):
    facts = extract(
        tmp_path,
        f"""
extern unsigned wasm_runtime_addr_native_to_app(void *, void *);
unsigned wrap(void *env, void *p) {{
    return (unsigned)({intermediate})wasm_runtime_addr_native_to_app(env, p);
}}
""",
    )
    wrapper = next(f for f in facts["functions"] if f["name"] == "wrap")
    assert {"kind": "result_offset"} not in wrapper["memory_evidence"]


def test_module_allocation_zero_or_offset_assignment_is_recognized(tmp_path):
    facts = extract(
        tmp_path,
        """
extern unsigned long long wasm_runtime_module_malloc(void *, unsigned long long, void **);
unsigned allocate(void *env, unsigned size) {
 unsigned offset = 0;
 if (size) offset = (unsigned)wasm_runtime_module_malloc(env, size, (void **)0);
 return offset;
}
""",
    )
    fn = next(f for f in facts["functions"] if f["name"] == "allocate")
    assert {"kind": "result_offset"} in fn["memory_evidence"]


def test_allocation_alias_written_with_unknown_value_is_unverified(tmp_path):
    facts = extract(
        tmp_path,
        """
extern unsigned long long wasm_runtime_module_malloc(void *, unsigned long long, void **);
unsigned allocate(void *env, unsigned size) {
 unsigned offset = 0;
 offset = (unsigned)wasm_runtime_module_malloc(env, size, (void **)0);
 if (size) offset = size;
 return offset;
}
""",
    )
    fn = next(f for f in facts["functions"] if f["name"] == "allocate")
    assert {"kind": "result_offset"} not in fn["memory_evidence"]


def test_allocation_alias_escaped_to_unknown_function_is_unverified(tmp_path):
    facts = extract(
        tmp_path,
        """
extern unsigned long long wasm_runtime_module_malloc(void *, unsigned long long, void **);
extern void change(unsigned *);
unsigned allocate(void *env, unsigned size) {
 unsigned offset = 0;
 offset = (unsigned)wasm_runtime_module_malloc(env, size, (void **)0);
 change(&offset);
 return offset;
}
""",
    )
    fn = next(f for f in facts["functions"] if f["name"] == "allocate")
    assert {"kind": "result_offset"} not in fn["memory_evidence"]


def test_uninitialized_allocation_alias_is_unverified(tmp_path):
    facts = extract(
        tmp_path,
        """
extern unsigned long long wasm_runtime_module_malloc(void *, unsigned long long, void **);
unsigned allocate(void *env, unsigned size) {
 unsigned offset;
 if (size) offset = (unsigned)wasm_runtime_module_malloc(env, size, (void **)0);
 return offset;
}
""",
    )
    fn = next(f for f in facts["functions"] if f["name"] == "allocate")
    assert {"kind": "result_offset"} not in fn["memory_evidence"]


@pytest.mark.parametrize("implementation", [False, True])
def test_optimizer_introduced_calloc_uses_builtin_header(linux_build, tmp_path, implementation):
    guest = tmp_path / "guest.c"
    guest.write_text("""
#include <stdlib.h>
#include <string.h>
void *run(size_t n) {
    void *p = malloc(n + 16);
    if (p) memset(p, 0, n + 16);
    return p;
}
""")
    build_guest(guest, tmp_path, "wasm32-wasi", "-O2", "-flto")
    options = ["--implementation"] if implementation else []
    result = invoke(
        tmp_path,
        "check",
        *options,
        native_db=linux_build,
        guest_db=tmp_path / "guest_commands.json",
    )
    assert [i["field"] for i in result["imports"]] == ["calloc"]
    assert result["exit_code"] == 0, result["findings"]


def test_unused_system_declaration_requires_builtin_provider(tmp_path):
    from utils.checks.guest import find_candidates

    (tmp_path / "api.h").write_text("#pragma clang system_header\nextern int demo_unused(void);\n")
    unit = extract(tmp_path, '#include "api.h"\n', mode="guest", flags=("--target=wasm32",))
    imp = {"module": "env", "field": "demo_unused"}
    builtin = {"table": "native_symbols_libc_builtin", "field": "demo_unused"}
    assert find_candidates(imp, [unit], builtin)
    assert not find_candidates(imp, [unit], dict(builtin, table="unrelated"))
    assert not find_candidates(imp, [unit], dict(builtin, field="alias"))
    assert not find_candidates(dict(imp, module="sensor"), [unit], builtin)


@pytest.mark.parametrize("implementation", [False, True])
def test_wasi_libc_byte_copy_against_linux_runtime(linux_build, tmp_path, implementation):
    guest = tmp_path / "guest.c"
    guest.write_text("""
#include <string.h>
__attribute__((export_name("run"))) int run(void) {
    char src[8] = {1};
    char dst[8];
    memcpy(dst, src, sizeof(src));
    return dst[0];
}
""")
    build_guest(guest, tmp_path, "wasm32-wasi", "-O0", "-fno-builtin")
    options = ["--implementation"] if implementation else []
    report = invoke(
        tmp_path,
        "check",
        *options,
        native_db=linux_build,
        guest_db=tmp_path / "guest_commands.json",
    )
    assert report["exit_code"] == (0 if implementation else 2), report["findings"]
    assert {i["field"] for i in report["imports"]} == {"memcpy"}
    assert all(
        i["status"] == ("verified" if implementation else "unverified") for i in report["imports"]
    )
