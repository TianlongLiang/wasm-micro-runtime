"""Check module scope and reviewed registration evidence on linked imports."""

import pytest

from .cli_helpers import build_api, invoke

GUEST = """
__attribute__((import_module("env"),import_name("api"))) extern int raw(int);
int run(void) { return raw(1); }
"""
WRAPPER = "static int wrap(wasm_exec_env_t env, int value) { return value; }"


def prepare(tmp_path, setup, declarations="", wrapper=WRAPPER):
    build_api(tmp_path, GUEST, wrapper, "(i)i")
    source = tmp_path / "native.c"
    code = source.read_text().split("void install")[0] + declarations
    source.write_text(code + "\nvoid install(void) {\n" + setup + "\n}\n")
    return source


@pytest.mark.parametrize("forward", [False, True])
@pytest.mark.parametrize("intermediate", [False, True])
def test_unknown_helper_label_does_not_limit_provider_uncertainty(tmp_path, forward, intermediate):
    declarations = """
static NativeSymbol more[] = {{"api", wrap, "(i)i", 0}};
extern int load(const char *, NativeSymbol *, unsigned);
"""
    if forward:
        declarations += """
int load(const char *key, NativeSymbol *p, unsigned n) {
    return wasm_runtime_register_natives(key, p, n);
}
"""
    if intermediate:
        declarations += """
static int add(const char *key, NativeSymbol *p, unsigned n) { return load(key,p,n); }
"""
    helper = "add" if intermediate else "load"
    prepare(
        tmp_path,
        'wasm_runtime_register_natives("env",table,1);\n' + helper + '("label",more,1);',
        declarations,
    )
    report = invoke(tmp_path)
    (item,) = report["imports"]
    assert report["exit_code"] == (0 if forward else 2)
    assert item["provider_complete"] == forward
    assert item["status"] == ("verified" if forward else "unverified")
    if not forward:
        assert item["candidate_provider"]["table"] == "table"
        assert all(not finding.get("registration_module") for finding in report["findings"])
