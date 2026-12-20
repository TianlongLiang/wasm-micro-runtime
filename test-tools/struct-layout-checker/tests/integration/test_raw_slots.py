"""Erased integer import slots retain ABI checks without inventing C pointees."""

import pytest

from .cli_helpers import build_api, invoke


@pytest.mark.parametrize("implementation", [False, True])
def test_sdk_length_calculation_leaves_memory_unverified_without_false_width_mismatch(
    tmp_path, implementation
):
    guest = """
typedef unsigned short Flags;
__attribute__((import_module("env"), import_name("api")))
extern int raw(int path, int size, int flags);
static int sdk(const char *path, Flags flags) {
    unsigned length = 0;
    while (path[length]) ++length;
    return raw((int)path, length, flags);
}
int run(void) { return sdk("file", 1); }
"""
    wrapper = """
int wrap(wasm_exec_env_t env, const char *path, unsigned size, unsigned short flags) {
    return flags + !!path + size;
}
"""
    build_api(tmp_path, guest, wrapper, "(*~i)i")
    flags = ["--implementation"] if implementation else []
    report = invoke(tmp_path, "check", *flags)
    assert report["exit_code"] == 2, report
    assert report["imports"][0]["provider_complete"]
    assert report["imports"][0]["status"] == "unverified"
    assert {f["code"] for f in report["findings"]} == {"MEMORY_ROLE"}
    assert {f["path"] for f in report["findings"]} == {"param[0]"}


def test_explicit_typed_flags_still_mismatch_when_the_guest_declares_a_wider_type(tmp_path):
    guest = """
extern int api(const char *path, unsigned length, unsigned flags);
int run(void) { return api("file", 4, 1); }
"""
    wrapper = """
int wrap(wasm_exec_env_t env, const char *path, unsigned size, unsigned short flags) {
    return flags;
}
"""
    build_api(tmp_path, guest, wrapper, "(*~i)i")
    report = invoke(tmp_path)
    assert report["exit_code"] == 1
    assert any(
        f["status"] == "mismatch" and f["code"] == "WRAPPER_NARROW" and f["path"] == "param[2]"
        for f in report["findings"]
    )
