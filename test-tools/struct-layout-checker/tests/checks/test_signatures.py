"""Calling convention checks, including the actual WAMR signature checker."""

import shutil
import subprocess

import pytest

from utils.checks.bindings import _features
from utils.checks.signatures import check_wrapper, decode

from ..paths import FIXTURES, ROOT


def integer(size=4):
    return {"kind": "int", "size": size, "spelling": "int"}


def pointer(spelling="void *", pointee=None):
    return {
        "kind": "pointer",
        "size": 8,
        "spelling": spelling,
        "pointee": pointee or {"kind": "void", "size": 0},
    }


def registration(signature="(i)i", params=None, result=None, mode="normal"):
    return {
        "module": "env",
        "field": "foo",
        "signature": signature,
        "mode": mode,
        "function": {
            "params": params if params is not None else [pointer("wasm_exec_env_t"), integer()],
            "result": result or integer(),
            "variadic": False,
            "defined": True,
        },
    }


def codes(rows):
    return {x["code"] for x in rows}


def test_decode_entire_signature_and_pointer_length():
    shape = decode("(iI*~$fF)i")
    assert shape["params"] == ["i32", "i64", "i32", "i32", "i32", "f32", "f64"]
    assert shape["results"] == ["i32"]
    assert shape["codes"] == ["i", "I", "*", "~", "$", "f", "F"]


@pytest.mark.parametrize(
    "sig", ["x", "(i", "(i))", "(~)i", "(i~)i", "(*)*", "()ii", "()v", "(i)itail"]
)
def test_malformed_signatures(sig):
    with pytest.raises(ValueError):
        decode(sig)


def test_missing_signatures_are_distinct():
    assert decode(None)["state"] == "null"
    assert decode("")["state"] == "empty"
    assert decode("()")["state"] == "present"


@pytest.mark.parametrize("typ", ["v128", "funcref", "unsupported"])
def test_unsupported_import_is_incomplete(typ):
    issues = check_wrapper(registration(), {"params": [typ], "results": ["i32"]})
    assert any(f["status"] == "unverified" for f in issues)


def test_wrapper_checks_environment_width_result_and_guest_independently():
    assert not check_wrapper(registration())
    assert "WRAPPER_ENV" in codes(check_wrapper(registration(params=[integer(), integer()])))
    assert "WRAPPER_TYPE" in codes(
        check_wrapper(registration(params=[pointer("wasm_exec_env_t"), integer(8)]))
    )
    assert "WRAPPER_TYPE" in codes(check_wrapper(registration(result=integer(8))))
    imp = {"params": ["i64"], "results": ["i32"]}
    findings = check_wrapper(registration(), imp)
    assert codes(findings) == {"IMPORT_TYPE"}
    assert findings[0]["path"] == "param[0]"


def test_missing_signature_compares_directly_and_never_converts_pointers():
    imp = {"params": ["i32"], "results": ["i32"]}
    assert not check_wrapper(registration(None), imp)
    ptr_reg = registration(None, [pointer("wasm_exec_env_t"), pointer()])
    assert any(x["status"] == "unverified" for x in check_wrapper(ptr_reg, imp))


def test_bool_result_stays_unverified_and_suggests_a_32_bit_wrapper_result():
    reg = registration(result={"kind": "bool", "size": 1, "spelling": "_Bool"})
    (issue,) = check_wrapper(reg)
    assert (issue["status"], issue["code"], issue["path"]) == (
        "unverified",
        "WRAPPER_TYPE",
        "result",
    )
    assert "Return int32_t" in issue["message"]


@pytest.mark.parametrize(
    "signature,result",
    [
        ("(i)I", {"kind": "bool", "size": 1, "spelling": "_Bool"}),
        ("(i)i", {"kind": "int", "size": 1, "spelling": "char"}),
    ],
)
def test_32_bit_result_hint_requires_bool_and_an_i32_result(signature, result):
    (issue,) = check_wrapper(registration(signature, result=result))
    assert "Return int32_t" not in issue["message"]
    assert issue["status"] == "unverified"


def test_raw_arguments_remain_unverified():
    reg = registration(
        "(iiiiiiii)i",
        [pointer("wasm_exec_env_t"), pointer("uint64_t *", integer(8))],
        {"kind": "void"},
        "raw",
    )
    rows = check_wrapper(reg, {"params": ["i32"] * 8, "results": ["i32"]})
    assert codes(rows) == {"RAW_ARGUMENTS"}
    assert rows[0]["status"] == "unverified"


@pytest.mark.parametrize(
    "target,size,status",
    [
        ("x86_64-pc-linux-gnu", 1, None),
        ("x86_64-pc-linux-gnu", 4, "mismatch"),
        ("arm-unknown-linux-gnueabi", 1, "unverified"),
    ],
)
def test_narrow_integer_target_rule(target, size, status):
    reg = registration(params=[pointer("wasm_exec_env_t"), integer(1)])
    reg["target"] = target
    issues = check_wrapper(
        reg, {"params": ["i32"], "results": ["i32"], "guest": {"params": [integer(size)]}}
    )
    assert [f["status"] for f in issues] == ([status] if status else [])


def raw_narrow_import(target="x86_64-pc-linux-gnu"):
    reg = registration("(*i)i", [pointer("wasm_exec_env_t"), pointer(), integer(2)])
    reg["target"] = target
    imp = {
        "params": ["i32", "i32"],
        "results": ["i32"],
        "guest": {"raw_import": True, "params": [integer(), integer()]},
    }
    return reg, imp


def test_raw_integer_slots_do_not_claim_a_narrow_guest_c_type():
    reg, imp = raw_narrow_import()
    assert check_wrapper(reg, imp) == []


@pytest.mark.parametrize("target", ["i386-unknown-linux-gnu", "arm-unknown-linux-gnueabi"])
def test_raw_narrow_slot_still_requires_a_supported_native_target(target):
    reg, imp = raw_narrow_import(target)
    assert [(f["status"], f["code"], f["path"]) for f in check_wrapper(reg, imp)] == [
        ("unverified", "WRAPPER_NARROW", "param[1]")
    ]


@pytest.mark.parametrize(
    "declaration", [{}, {"facade_bypassed": True}, {"forwarding_import": {"field": "foo"}}]
)
def test_raw_slot_exception_does_not_hide_a_typed_or_bypassed_contract(declaration):
    reg, imp = raw_narrow_import()
    imp["guest"].update(declaration)
    if not declaration:
        imp["guest"].pop("raw_import")
    assert [(f["status"], f["code"]) for f in check_wrapper(reg, imp)] == [
        ("mismatch", "WRAPPER_NARROW")
    ]


def test_explicit_typed_import_keeps_the_narrow_width_check():
    reg, imp = raw_narrow_import()
    imp["guest"]["params"][0] = pointer()
    assert [(f["status"], f["code"]) for f in check_wrapper(reg, imp)] == [
        ("mismatch", "WRAPPER_NARROW")
    ]


@pytest.mark.parametrize("kind", ["enum", "bool", "float", "pointer"])
def test_raw_import_does_not_erase_noninteger_declarations(kind):
    reg, imp = raw_narrow_import()
    imp["guest"]["params"][1]["kind"] = kind
    assert "WRAPPER_NARROW" in codes(check_wrapper(reg, imp))


def test_raw_narrow_slot_preserves_linked_type_mismatch():
    reg, imp = raw_narrow_import()
    imp["params"][1] = "i64"
    issues = check_wrapper(reg, imp)
    assert any(f["code"] == "IMPORT_TYPE" and f["status"] == "mismatch" for f in issues)


def test_raw_scalar_only_declaration_keeps_the_c_width_check():
    reg = registration(params=[pointer("wasm_exec_env_t"), integer(2)])
    reg["target"] = "x86_64-pc-linux-gnu"
    imp = {
        "params": ["i32"],
        "results": ["i32"],
        "guest": {"raw_import": True, "params": [integer()]},
    }
    assert [(f["status"], f["code"]) for f in check_wrapper(reg, imp)] == [
        ("mismatch", "WRAPPER_NARROW")
    ]


def test_raw_mixed_pointer_declaration_keeps_the_c_width_check():
    reg, imp = raw_narrow_import()
    reg["signature"] = "(*i*)i"
    reg["function"]["params"].append(pointer())
    imp["params"].append("i32")
    imp["guest"]["params"].append(pointer())
    assert [(f["status"], f["code"]) for f in check_wrapper(reg, imp)] == [
        ("mismatch", "WRAPPER_NARROW")
    ]


def test_unknown_signature_is_not_a_null_signature():
    reg = registration(None)
    reg["signature_state"] = "unresolved"
    assert "SIGNATURE_UNRESOLVED" in codes(
        check_wrapper(reg, {"params": ["i32"], "results": ["i32"]})
    )


def test_string_annotation_requires_a_character_pointer():
    reg = registration("($)i", [pointer("wasm_exec_env_t"), pointer("int *", integer())])
    assert "WRAPPER_TYPE" in codes(check_wrapper(reg))


def test_environment_pointer_alias_uses_canonical_identity():
    env = pointer("my_env_alias")
    env["canonical"] = "struct WASMExecEnv *"
    assert not check_wrapper(registration(params=[env, integer()]))
    env["canonical"] = "struct WASMExecEnvLookalike *"
    assert "WRAPPER_ENV" in codes(check_wrapper(registration(params=[env, integer()])))


def test_multivalue_and_unknown_reference_are_unverified():
    rows = check_wrapper(registration(), {"params": ["i32"], "results": ["i32", "i32"]})
    assert any(x["status"] == "unverified" for x in rows)


def test_external_declaration_without_definition_remains_unverified():
    reg = registration()
    reg["function"]["defined"] = False
    assert "WRAPPER_DEFINITION" in codes(
        check_wrapper(reg, {"params": ["i32"], "results": ["i32"]})
    )


def test_extracted_reference_type_feature_controls_signature():
    reg = registration("(r)r", [pointer("wasm_exec_env_t"), integer(8)], integer(8))
    reg["features"] = {"reference_types": False}
    assert "SIGNATURE" in codes(check_wrapper(reg))
    reg["features"]["reference_types"] = True
    assert not check_wrapper(reg)


def test_nonstandard_calling_convention_stays_unverified():
    reg = registration()
    reg["function"]["calling_convention"] = "unsupported"
    assert "WRAPPER_ABI" in codes(check_wrapper(reg))


def test_gc_build_still_checks_numeric_signatures():
    assert decode("(i)i", {"reference_types": True, "gc": True})["params"] == ["i32"]
    with pytest.raises(ValueError, match="GC reference"):
        decode("(r)r", {"reference_types": True, "gc": True})


def test_missing_environment_with_reference_return_does_not_crash():
    reg = registration("()r", [], integer(8))
    reg["features"] = {"reference_types": True}
    assert "WRAPPER_ENV" in codes(check_wrapper(reg))


def test_bad_signature_retains_missing_definition_evidence():
    reg = registration("bad")
    reg["function"]["defined"] = False
    issues = check_wrapper(reg)
    assert codes(issues) == {"SIGNATURE", "WRAPPER_DEFINITION"}


def test_linux_x86_64_narrow_slots_with_runtime_trampoline(tmp_path):
    """Exercise signed, unsigned and boolean arguments in registers and on the stack."""
    source = FIXTURES / "trampoline.c"
    asm = ROOT / "core/iwasm/common/arch/invokeNative_em64.s"
    subprocess.run(
        ["clang", "-O2", source, "-x", "assembler-with-cpp", asm, "-o", tmp_path / "trampoline"],
        check=True,
    )
    subprocess.run([tmp_path / "trampoline"], check=True)


@pytest.fixture(scope="module")
def wamr_checker(tmp_path_factory):
    cc = shutil.which("cc")
    if not cc:
        pytest.fail("native C compiler required for WAMR resolver cross-check")
    source = (ROOT / "core/iwasm/common/wasm_native.c").read_text()
    functions = source[
        source.index("static bool\ncompare_type_with_signature") : source.index(
            "static bool\nregister_natives"
        )
    ]
    harness = (FIXTURES / "resolver_harness.c").read_text()
    folder = tmp_path_factory.mktemp("wamr_resolver")
    path = folder / "checker.c"
    path.write_text(harness.replace("/* WAMR_RESOLVER_SOURCE */", functions))
    binaries = {}
    for enabled in (0, 1):
        exe = folder / f"checker-{enabled}"
        subprocess.run([cc, f"-DWASM_ENABLE_REF_TYPES={enabled}", path, "-o", exe], check=True)
        binaries[enabled] = exe
    return binaries


@pytest.mark.parametrize(
    "sig,params,result",
    [
        ("(iI*~)i", "iIii", "i"),
        ("(ii*~)i", "iIii", "i"),
        ("(iI*~)i", "iIii", "I"),
        ("(*)i", "i", "i"),
        ("($)", "i", ""),
        ("(~)i", "i", "i"),
        ("(i~)", "ii", ""),
        ("()", "", ""),
        ("()ii", "", "i"),
        ("()*", "", "i"),
        ("(fF)F", "fF", "F"),
        ("(i)", "i", "i"),
        ("", "iI", "I"),
        ("<NULL>", "iI", "I"),
    ],
)
def test_signature_matches_actual_wamr_checker(wamr_checker, sig, params, result):
    rc = subprocess.run([wamr_checker[0], sig, params, result]).returncode
    assert rc in (0, 1)
    mapping = {"i": "i32", "I": "i64", "f": "f32", "F": "f64"}
    try:
        shape = decode(None if sig == "<NULL>" else sig)
        tool_accepts = shape["state"] != "present" or (
            shape["params"] == [mapping[c] for c in params]
            and shape["results"] == [mapping[c] for c in result]
        )
    except ValueError:
        tool_accepts = False
    assert tool_accepts == (rc == 0)


def test_reference_feature_matches_runtime(wamr_checker):
    assert subprocess.run([wamr_checker[0], "(r)r", "r", "r"]).returncode == 1
    with pytest.raises(ValueError):
        decode("(r)r", {"reference_types": False})
    assert subprocess.run([wamr_checker[1], "(r)r", "r", "r"]).returncode == 0
    assert decode("(r)r", {"reference_types": True})["results"] == ["externref"]


@pytest.mark.parametrize("features", [{"unknown": True}, {"reference_types": True, "gc": True}])
def test_reference_uncertainty_does_not_hide_independent_mismatches(features):
    reg = registration("(ri)i", [integer(), integer(8), integer(8)])
    reg["features"] = features
    rows = check_wrapper(reg, {"params": ["externref", "f32"], "results": ["f64"]})
    failures = {(f["code"], f["path"]) for f in rows if f["status"] == "mismatch"}
    assert failures == {
        ("WRAPPER_ENV", "environment"),
        ("WRAPPER_TYPE", "param[1]"),
        ("IMPORT_TYPE", "param[1]"),
        ("IMPORT_TYPE", "result"),
    }
    assert any(f["status"] == "unverified" for f in rows)


def test_unknown_reference_settings_still_require_valid_signature_and_reference_slot():
    reg = dict(registration("(r~)i"), features={"unknown": True})
    assert any(f["code"] == "SIGNATURE" and f["status"] == "mismatch" for f in check_wrapper(reg))
    reg["signature"] = "(r)i"
    rows = check_wrapper(reg, {"params": ["i32"], "results": ["i32"]})
    assert any(f["code"] == "IMPORT_TYPE" and f["status"] == "mismatch" for f in rows)
    assert not any(f["code"] == "WRAPPER_TYPE" for f in rows)


def test_multivalue_does_not_hide_parameter_mismatch():
    issues = check_wrapper(registration(), {"params": ["f32"], "results": ["i32", "i32"]})
    assert any(f["status"] == "unverified" and f["path"] == "result" for f in issues)
    assert any(f["status"] == "mismatch" and f["path"] == "param[0]" for f in issues)


@pytest.mark.parametrize("size", [1, 2])
@pytest.mark.parametrize("guest_signed,native_signed", [(True, False), (False, True), (True, True)])
def test_narrow_integer_value_range_is_not_silently_changed(size, guest_signed, native_signed):
    native = dict(integer(size), signed=native_signed)
    reg = registration(params=[pointer("wasm_exec_env_t"), native])
    reg["target"] = "x86_64-pc-linux-gnu"
    imp = {
        "params": ["i32"],
        "results": ["i32"],
        "guest": {"params": [dict(integer(size), signed=guest_signed)]},
    }
    issues = check_wrapper(reg, imp)
    if guest_signed == native_signed:
        assert not issues
    else:
        assert [(i["status"], i["code"], i["path"]) for i in issues] == [
            ("unverified", "WRAPPER_NARROW", "param[0]")
        ]


def test_unsigned_byte_cannot_establish_a_boolean_contract():
    native = dict(integer(1), kind="bool", signed=False)
    reg = registration(params=[pointer("wasm_exec_env_t"), native])
    reg["target"] = "x86_64-pc-linux-gnu"
    imp = {
        "params": ["i32"],
        "results": ["i32"],
        "guest": {"params": [dict(integer(1), signed=False)]},
    }
    assert "WRAPPER_NARROW" in codes(check_wrapper(reg, imp))
    imp["guest"]["params"] = [native]
    assert not check_wrapper(reg, imp)


def test_unknown_signature_retains_environment_and_arity_findings():
    reg = registration(None, [integer(), integer(8)])
    reg["signature_state"] = "unresolved"
    imp = {"params": ["i32", "f32"], "results": ["i32"]}
    issues = check_wrapper(reg, imp)
    assert {(f["code"], f["path"]) for f in issues if f["status"] == "mismatch"} == {
        ("WRAPPER_ENV", "environment"),
        ("WRAPPER_TYPE", "param"),
        ("WRAPPER_TYPE", "param[0]"),
    }
    assert codes(check_wrapper(reg)) == {"SIGNATURE_UNRESOLVED", "WRAPPER_ENV"}


def test_unknown_signature_cannot_assume_pointer_or_reference_conversion():
    reg = registration(None, [pointer("wasm_exec_env_t"), pointer(), integer(8)], integer(8))
    reg["signature_state"] = "unresolved"
    imp = {"params": ["i32", "externref"], "results": ["externref"]}
    issues = check_wrapper(reg, imp)
    assert [(f["status"], f["code"]) for f in issues] == [("unverified", "SIGNATURE_UNRESOLVED")]


@pytest.mark.parametrize(
    "settings",
    [
        {"source": "native.i", "feature_macros": {}, "feature_macros_lost": True},
        {"source": "native.c", "feature_macros": {"WASM_ENABLE_REF_TYPES": None}},
    ],
)
def test_missing_reference_configuration_is_not_a_proven_mismatch(settings):
    reg = {"signature": "(r)i", "features": _features([settings], []), "function": None}
    issues = check_wrapper(reg)
    assert "FEATURE_CONFIG" in codes(issues)
    assert not any(f["status"] == "mismatch" for f in issues)
    reg["features"] = {"reference_types": False}
    assert any(f["status"] == "mismatch" for f in check_wrapper(reg))
