"""Compile real declarations to distinguish data addresses from callbacks."""

import pytest

from utils.checks.contracts import check_address_abi

from ..ast_helpers import extract
from .cli_helpers import build_api, build_native, invoke


@pytest.mark.parametrize("result", ["void *", "unsigned *", "struct Packet *", "void **"])
@pytest.mark.parametrize("native", ["unsigned", "int", "unsigned long long", "void *"])
@pytest.mark.parametrize("implementation", [False, True])
def test_compiled_pointer_returns_require_unsigned_32_bit_storage(
    tmp_path, result, native, implementation
):
    guest = f"struct Packet {{unsigned value;}}; extern {result} api(void); int run(void){{return !!api();}}"
    wrapper = f"{native} wrap(wasm_exec_env_t env){{return 0;}}"
    build_api(tmp_path, guest, wrapper, "()i")
    report = invoke(tmp_path, "check", *(["--implementation"] if implementation else []))
    expected = 1
    if native == "unsigned":
        expected = 2 if result == "void **" or implementation else 0
    assert report["exit_code"] == expected, report["findings"]
    issues = [f for f in report["findings"] if f["code"] == "ADDRESS_ABI"]
    assert len(issues) == int(native != "unsigned")
    if issues:
        assert issues[0]["path"] == "result" and issues[0]["status"] == "mismatch"
        if result != "void **" and not implementation:
            assert not any(
                f["code"] == "MEMORY_ROLE" and f["path"] == "result" for f in report["findings"]
            )


@pytest.mark.parametrize("signature", ["(i)i", None, ""])
@pytest.mark.parametrize("native", ["unsigned", "int"])
def test_explicit_guest_addresses_still_need_a_pointee_contract(tmp_path, signature, native):
    guest = "struct Packet{unsigned value;}; extern int api(struct Packet *); int run(void){return api(0);}"
    wrapper = f"int wrap(wasm_exec_env_t env,{native} offset){{return 0;}}"
    build_api(tmp_path, guest, wrapper, signature or "")
    if signature is None:
        source = tmp_path / "native.c"
        source.write_text(source.read_text().replace('"api", wrap, "",', '"api", wrap, 0,'))
        build_native(tmp_path)
    report = invoke(tmp_path)
    assert report["imports"][0]["signature"] == signature
    assert report["exit_code"] == (2 if native == "unsigned" else 1)
    assert any(f["code"] == "MEMORY_ROLE" for f in report["findings"])
    assert any(f["code"] == "ADDRESS_ABI" for f in report["findings"]) == (native == "int")


def test_actual_extractor_function_pointers_do_not_become_linear_memory_offsets(tmp_path):
    unit = extract(
        tmp_path,
        "typedef int(*Callback)(int); Callback result(void){return 0;} int argument(void *env,Callback cb){return 0;}",
    )
    functions = {f["name"]: f for f in unit["functions"]}
    reg = {
        "signature": "()i",
        "function": {"params": [], "result": {"kind": "int", "size": 4, "signed": True}},
    }
    assert check_address_abi(reg, functions["result"]) == []
    arg = functions["argument"]
    reg = {
        "signature": "(i)i",
        "function": {"params": [arg["params"][0], {"kind": "int", "size": 4, "signed": True}]},
    }
    assert check_address_abi(reg, dict(arg, params=arg["params"][1:])) == []
