"""Guest data addresses require an unsigned wasm32 native representation."""

import pytest

from utils.checks import contracts


def pointer(pointee=None, size=4):
    return {"kind": "pointer", "size": size, "pointee": pointee or {"kind": "void"}}


def integer(size=4, signed=False, kind="int"):
    return {"kind": kind, "size": size, "signed": signed}


def contract(native, guest, *, result=True, signature=None):
    sig = signature if signature is not None else "()i" if result else "(i)"
    reg = {
        "signature": sig,
        "mode": "normal",
        "function": {
            "params": [pointer()] + ([] if result else [native]),
            "result": native if result else {"kind": "void"},
        },
    }
    fn = {"params": [] if result else [guest], "result": guest if result else {"kind": "void"}}
    return reg, fn


@pytest.mark.parametrize("result", [True, False])
@pytest.mark.parametrize(
    "native,status",
    [
        (integer(), None),
        (integer(signed=True), "mismatch"),
        (integer(8), "mismatch"),
        (integer(2), "mismatch"),
        (integer(kind="bool"), "mismatch"),
        (integer(kind="enum"), "mismatch"),
        (integer(kind="float"), "mismatch"),
        (pointer(), "mismatch"),
        ({"kind": "int", "size": 4}, "unverified"),
        ({"kind": "int", "signed": False}, "unverified"),
        ({"kind": "unknown"}, "unverified"),
        ({"kind": "unsupported"}, "unverified"),
    ],
)
def test_address_representation_requires_unsigned_int32(native, status, result):
    reg, fn = contract(native, pointer(), result=result)
    findings = contracts.check_address_abi(reg, fn)
    assert [(f["code"], f["status"], f["path"]) for f in findings] == (
        [] if status is None else [("ADDRESS_ABI", status, "result" if result else "param[0]")]
    )


@pytest.mark.parametrize("signature", ["(*)", "($)"])
def test_automatic_conversion_uses_native_pointer(signature):
    reg, fn = contract(
        pointer(), pointer({"kind": "int", "size": 1}), result=False, signature=signature
    )
    assert contracts.check_address_abi(reg, fn) == []


@pytest.mark.parametrize("pointee", [{"kind": "unsupported"}, {"kind": "function"}])
def test_callback_and_unknown_pointers_are_outside_data_address_rule(pointee):
    reg, fn = contract(integer(signed=True), pointer(pointee))
    assert contracts.check_address_abi(reg, fn) == []


@pytest.mark.parametrize("signature", [None, ""])
def test_missing_signature_still_requires_unsigned_explicit_argument(signature):
    reg, fn = contract(integer(signed=True), pointer(), result=False)
    reg["signature"] = signature
    assert contracts.check_address_abi(reg, fn)[0]["status"] == "mismatch"


@pytest.mark.parametrize("change", ["raw", "unresolved", "invalid", "nonwasm32", "variadic"])
def test_unknown_call_contract_does_not_invent_address_requirements(change):
    reg, fn = contract(integer(signed=True), pointer())
    if change == "raw":
        reg["mode"] = "raw"
    if change == "unresolved":
        reg["signature_state"] = "unresolved"
    if change == "invalid":
        reg["signature"] = "broken"
    if change == "nonwasm32":
        fn["result"]["size"] = 8
    if change == "variadic":
        fn["variadic"] = True
    assert contracts.check_address_abi(reg, fn) == []


def test_default_accepts_pointer_return_without_implementation_observations():
    reg, fn = contract(integer(), pointer({"kind": "record", "record": "Packet"}))
    assert contracts.check_declared_memory(reg, fn, {}, {}) == ([], [])


@pytest.mark.parametrize("signature", [None, ""])
def test_direct_numeric_return_can_represent_guest_address_without_a_signature(signature):
    reg, fn = contract(integer(), pointer())
    reg["signature"] = signature
    assert contracts.check_address_abi(reg, fn) == []
    assert contracts.check_declared_memory(reg, fn, {}, {}) == ([], [])


def test_pointer_list_return_does_not_verify_inner_address_translation():
    reg, fn = contract(integer(), pointer(pointer()))
    assert contracts.check_address_abi(reg, fn) == []
    findings, _ = contracts.check_declared_memory(reg, fn, {}, {})
    assert [(f["status"], f["code"]) for f in findings] == [("unverified", "MEMORY_ROLE")]


def test_failed_result_representation_does_not_duplicate_memory_finding():
    reg, fn = contract(integer(signed=True), pointer())
    assert contracts.check_address_abi(reg, fn)[0]["status"] == "mismatch"
    assert contracts.check_declared_memory(reg, fn, {}, {}) == ([], [])


def test_explicit_argument_keeps_memory_contract_unverified():
    reg, fn = contract(integer(), pointer({"kind": "record", "record": "Packet"}), result=False)
    findings, checked = contracts.check_declared_memory(reg, fn, {}, {})
    assert [(f["code"], f["status"]) for f in findings] == [("MEMORY_ROLE", "unverified")]
    assert checked == []
