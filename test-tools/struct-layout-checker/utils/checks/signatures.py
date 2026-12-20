"""WAMR signature grammar and target-specific native calling conventions."""

from typing import NamedTuple

from ..reporting.findings import finding


def decode(signature, features=None):
    """Decode one complete signature, retaining absent and empty states.

    ``codes`` has one item per guest argument. A length marker therefore
    occupies its own argument position, just as in wasm_native.c.
    """
    features = features or {}
    if signature is None or signature == "":
        return {
            "state": "null" if signature is None else "empty",
            "params": [],
            "results": [],
            "codes": [],
            "result_code": None,
        }
    if not isinstance(signature, str) or not signature.startswith("(") or ")" not in signature:
        raise ValueError("signature requires a parenthesized argument list")
    args, result = signature[1:].split(")", 1)
    numeric = {"i": "i32", "I": "i64", "f": "f32", "F": "f64"}
    if features.get("reference_types", False):
        if "r" in args + result and features.get("gc", False):
            raise ValueError("GC reference representations require a supported target rule")
        numeric["r"] = "externref"
    params = []
    for i, code in enumerate(args):
        if code in numeric:
            params.append(numeric[code])
        elif code in "*$":
            params.append("i32")
        elif code == "~" and i and args[i - 1] == "*":
            params.append("i32")
        else:
            raise ValueError("invalid argument code %r at parameter %d" % (code, i))
    if result and (len(result) != 1 or result not in numeric):
        raise ValueError("result requires one enabled numeric/reference code")
    return {
        "state": "present",
        "params": params,
        "results": [numeric[result]] if result else [],
        "codes": list(args),
        "result_code": result or None,
    }


def _env(type_):
    return type_.get("kind") == "pointer" and (
        type_.get("spelling", "") == "wasm_exec_env_t"
        or type_.get("canonical", "") in ("struct WASMExecEnv *", "WASMExecEnv *")
        or type_.get("pointee", {}).get("spelling", "") in ("struct WASMExecEnv", "WASMExecEnv")
    )


def _scalar(type_):
    kind, size = type_.get("kind"), type_.get("size")
    if kind in ("int", "enum", "bool") and size in (4, 8):
        return "i32" if size == 4 else "i64"
    if kind == "float" and size in (4, 8):
        return "f32" if size == 4 else "f64"
    if kind == "void":
        return "void"
    return None


def check_lowering(fn, imp):
    """Check a guest C declaration against its lowered core Wasm type."""
    if not fn:
        return []
    if fn["variadic"] or len(fn["params"]) != len(imp["params"]):
        return [finding("unverified", "GUEST_ABI", "unmodeled guest lowering or arity")]
    pairs = [
        (f"param[{i}]", t, actual) for i, (t, actual) in enumerate(zip(fn["params"], imp["params"]))
    ]
    # The facade may discard the result or convert it after the imported call.
    result = fn.get("forwarding_import", {}).get("result", fn["result"])
    pairs.append(("result", result, next(iter(imp["results"]), "void")))
    errors = []
    for path, typ, actual in pairs:
        kind, size = typ["kind"], typ.get("size")
        expected = _scalar(typ)
        if (kind == "pointer" and size == 4) or (
            kind in ("enum", "int", "bool") and size in (1, 2)
        ):
            expected = "i32"
        if not expected:
            errors.append(finding("unverified", "GUEST_ABI", f"unsupported {kind} lowering", path))
        elif actual != expected:
            errors.append(
                finding("mismatch", "GUEST_TYPE", f"declaration {expected}, linked {actual}", path)
            )
    return errors


def _check_import(shape, import_, *, uncertain_refs=False):
    """Check linked vectors even when no C declaration is available."""
    rows = []
    for key, path in (("params", "param"), ("results", "result")):
        actual = import_[key]
        for index, value in enumerate(actual):
            if value not in ("i32", "i64", "f32", "f64", "externref"):
                rows.append(
                    finding(
                        "unverified",
                        "IMPORT_ABI",
                        f"unsupported Wasm type {value}",
                        path=f"param[{index}]" if key == "params" else path,
                    )
                )
        if shape["state"] != "present":
            continue
        if key == "results" and len(actual) > 1:
            continue
        expected = shape[key]
        if len(expected) != len(actual):
            rows.append(
                finding(
                    "mismatch",
                    "IMPORT_TYPE",
                    f"{path} arity expected {len(expected)}, found {len(actual)}",
                    path=path,
                )
            )
        for index, (left, right) in enumerate(zip(expected, actual)):
            if uncertain_refs and left == "externref" and right in ("funcref", "unsupported"):
                continue
            if left != right:
                rows.append(
                    finding(
                        "mismatch",
                        "IMPORT_TYPE",
                        f"expected {left}, found {right}",
                        path=f"param[{index}]" if key == "params" else path,
                        expected=left,
                        actual=right,
                    )
                )
    if shape["state"] == "present" and len(import_["results"]) > 1:
        rows.append(
            finding(
                "unverified",
                "IMPORT_TYPE",
                "multiple Wasm results require an explicit ABI model",
                path="result",
            )
        )
    return rows


def _narrow_issue(native, guest, path, target, pointer_size):
    # The Linux x86-64 trampoline passes the low i32 in an integer slot.
    # A typed guest must still agree on the bits consumed by the wrapper.
    if guest is not None:
        if guest.get("kind") not in ("int", "enum", "bool") or guest.get("size") != native["size"]:
            return finding(
                "mismatch",
                "WRAPPER_NARROW",
                "guest and native narrow parameter widths or kinds disagree",
                path,
                expected=guest.get("size"),
                actual=native["size"],
            )
        signedness = guest.get("signed"), native.get("signed")
        if (guest["kind"] == "bool") != (native["kind"] == "bool") or (
            None not in signedness and signedness[0] != signedness[1]
        ):
            return finding(
                "unverified",
                "WRAPPER_NARROW",
                "narrow arguments differ in signedness or Boolean interpretation",
                path,
                expected=guest.get("spelling"),
                actual=native.get("spelling"),
            )
    if target not in ("x86_64-pc-linux-gnu", "x86_64-unknown-linux-gnu") or pointer_size != 8:
        return finding(
            "unverified",
            "WRAPPER_NARROW",
            "narrow native integers are supported only on Linux x86-64",
            path,
        )
    return None


def _erased_import(guest, codes):
    """Identify integer-only imports whose converted pointer types were erased."""
    params = guest.get("params", [])
    return (
        guest.get("raw_import", False)
        and not guest.get("facade_bypassed")
        and "forwarding_import" not in guest
        and all(t.get("kind") == "int" and t.get("size") in (4, 8) for t in params)
        and any(code in ("*", "$") and typ.get("size") == 4 for typ, code in zip(params, codes))
    )


def _parameter_issue(native, wasm_type, code, pointer_size, target, index, guest, erased):
    path = f"param[{index}]"

    def mismatch(message, **details):
        return finding("mismatch", "WRAPPER_TYPE", message, path, **details)

    if code in ("*", "$"):
        if native["kind"] != "pointer":
            return mismatch("converted pointer requires a native pointer")
        pointee = native.get("pointee", {})
        if code == "$" and not (pointee.get("kind") == "int" and pointee.get("size") == 1):
            return mismatch("string conversion requires a byte character pointer")
        return None
    if code == "r":
        if native["kind"] != "int" or native.get("size") != pointer_size:
            return mismatch("externref requires a pointer-width integer")
        return None
    actual = _scalar(native)
    if actual == wasm_type:
        return None
    if (
        native["kind"] in ("int", "enum", "bool")
        and native.get("size") in (1, 2)
        and wasm_type == "i32"
    ):
        arg = guest[index] if index < len(guest) else None
        if erased and code == "i" and arg and arg.get("kind") == "int" and arg.get("size") == 4:
            # A raw i32 is a lowered slot, not the original narrow C type.
            # Native target support still decides whether the slot is usable.
            arg = None
        return _narrow_issue(native, arg, path, target, pointer_size)
    if actual is None:
        return finding(
            "unverified", "WRAPPER_TYPE", "native type requires an explicit ABI model", path
        )
    return mismatch(f"expected {wasm_type}, found {actual}", expected=wasm_type, actual=actual)


def _result_issue(native, results, code, pointer_size):
    if len(results) > 1:
        return finding("unverified", "WRAPPER_TYPE", "multiple result ABI is not modeled", "result")
    expected = results[0] if results else "void"
    actual = _scalar(native)
    matches = (
        native["kind"] == "int" and native.get("size") == pointer_size
        if code == "r"
        else actual == expected
    )
    if matches:
        return None
    message = f"expected return {expected}, found {actual or native.get('spelling', 'unknown')}"
    if native["kind"] == "bool" and expected == "i32":
        message += ". Return int32_t from the native wrapper for the i32 result"
    return finding(
        "mismatch" if actual is not None else "unverified",
        "WRAPPER_TYPE",
        message,
        "result",
    )


class Signature(NamedTuple):
    shape: dict | None
    uncertain_refs: bool
    issues: list

    @property
    def codes(self):
        return self.shape["codes"] if self.shape else []


def registration_signature(reg):
    """Decode once for both ABI and memory checks, retaining configuration gaps."""
    rows = []
    features = reg.get("features", {})
    # Uncertain reference representation cannot excuse an invalid signature,
    # a numeric import in a reference slot or an unrelated wrapper mismatch.
    uncertain_refs = "r" in (reg.get("signature") or "") and (
        features.get("unknown") or (features.get("reference_types") and features.get("gc"))
    )
    if uncertain_refs:
        if features.get("unknown"):
            message = "reference signature requires known native feature settings"
            if features.get("preprocessed"):
                message += " lost during preprocessing of " + ", ".join(features["preprocessed"])
            rows.append(finding("unverified", "FEATURE_CONFIG", message))
        else:
            rows.append(
                finding(
                    "unverified",
                    "SIGNATURE",
                    "GC reference representations require a supported target rule",
                )
            )
        # Decode the syntax only. No native representation is assumed for r.
        features = {"reference_types": True}
    try:
        shape = decode(reg.get("signature"), features)
    except ValueError as exc:
        rows.append(finding("mismatch", "SIGNATURE", str(exc)))
        shape = None
    return Signature(shape, bool(uncertain_refs), rows)


def check_wrapper(reg, import_=None, signature=None):
    """Check signature, linked Wasm type and native wrapper independently.

    Missing signatures use the direct scalar ABI. They do not enable WAMR's
    automatic app-offset conversion. Raw bodies remain unverified.
    """
    rows = []
    function = reg.get("function")
    if function is None:
        rows.append(
            finding(
                "unverified", "WRAPPER_MISSING", "registered function declaration is unresolved"
            )
        )
    elif not function["defined"]:
        rows.append(
            finding(
                "unverified",
                "WRAPPER_DEFINITION",
                "registered wrapper definition is outside the extracted build inputs",
            )
        )
    unresolved = reg.get("signature_state") == "unresolved"
    if unresolved:
        # No conversion code can change the arity or a numeric slot's width.
        # Keep those independent checks active even if this finding is waived.
        rows.append(
            finding(
                "unverified",
                "SIGNATURE_UNRESOLVED",
                "signature expression is unresolved and cannot be treated as NULL",
            )
        )
    shape, uncertain_refs, diagnostics = signature or registration_signature(reg)
    rows.extend(diagnostics)
    if shape is None:
        return rows
    if import_ is not None:
        rows.extend(_check_import(shape, import_, uncertain_refs=uncertain_refs))
    if function is None:
        return rows
    if function.get("probe_error"):
        return rows + [finding("unverified", "WRAPPER_EVIDENCE", function["probe_error"])]
    if function.get("calling_convention", "c") != "c":
        rows.append(
            finding("unverified", "WRAPPER_ABI", "native calling convention is unsupported")
        )
    params, result = function["params"], function["result"]
    if not params or not _env(params[0]):
        rows.append(
            finding(
                "mismatch",
                "WRAPPER_ENV",
                "first native parameter must be wasm_exec_env_t",
                path="environment",
            )
        )
    if function["variadic"]:
        rows.append(finding("unverified", "WRAPPER_VARIADIC", "variadic native ABI is not modeled"))
    native_params = params[1:]
    if reg.get("mode", "normal") == "raw":
        return rows + [
            finding("unverified", "RAW_ARGUMENTS", "raw argument unpacking is unsupported")
        ]
    present = shape["state"] == "present"
    expected = shape if present else import_
    if expected is None:
        if unresolved:
            return rows
        return rows + [
            finding(
                "unverified",
                "MISSING_SIGNATURE",
                "no signature or linked guest type supplies the call shape",
            )
        ]
    if len(native_params) != len(expected["params"]):
        rows.append(
            finding(
                "mismatch",
                "WRAPPER_TYPE",
                f"native arity expected {len(expected['params'])}, found {len(native_params)}",
                path="param",
            )
        )
    pointer_size = params[0].get("size") if params else None
    codes = shape["codes"] if present else [None] * len(expected["params"])
    guest_function = (import_ or {}).get("guest") or {}
    guest = guest_function.get("params", [])
    erased = _erased_import(guest_function, codes)
    for index, (type_, wasm_type, code) in enumerate(zip(native_params, expected["params"], codes)):
        if (uncertain_refs and code == "r") or (unresolved and wasm_type == "externref"):
            continue
        if unresolved and wasm_type == "i32" and type_.get("kind") == "pointer":
            continue  # A conversion might apply. Its signature is unknown.
        issue = _parameter_issue(
            type_, wasm_type, code, pointer_size, reg.get("target"), index, guest, erased
        )
        if issue:
            rows.append(issue)
    if not (
        (uncertain_refs and shape["result_code"] == "r")
        or (unresolved and expected["results"] == ["externref"])
    ):
        issue = _result_issue(result, expected["results"], shape["result_code"], pointer_size)
        if issue:
            rows.append(issue)
    return rows
