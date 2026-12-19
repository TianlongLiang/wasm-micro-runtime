"""WAMR signature grammar and target-specific native calling conventions."""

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


def _check_parameter(type_, wasm_type, code, pointer_size, reg, index, guest):
    path = f"param[{index}]"
    if code in ("*", "$"):
        if type_["kind"] != "pointer":
            return [
                finding(
                    "mismatch",
                    "WRAPPER_TYPE",
                    "converted pointer requires a native pointer",
                    path=path,
                )
            ]
        pointee = type_.get("pointee", {})
        if code == "$" and not (pointee.get("kind") == "int" and pointee.get("size") == 1):
            return [
                finding(
                    "mismatch",
                    "WRAPPER_TYPE",
                    "string conversion requires a byte character pointer",
                    path=path,
                )
            ]
        return []
    if code == "r":
        if type_["kind"] != "int" or type_.get("size") != pointer_size:
            return [
                finding(
                    "mismatch",
                    "WRAPPER_TYPE",
                    "externref requires a pointer-width integer",
                    path=path,
                )
            ]
        return []
    actual = _scalar(type_)
    if actual == wasm_type:
        return []
    if (
        type_["kind"] in ("int", "enum", "bool")
        and type_.get("size") in (1, 2)
        and wasm_type == "i32"
    ):
        # WAMR's Linux x86-64 trampoline passes the low i32 in an integer
        # argument slot. A typed guest must still agree on the consumed bits.
        if index < len(guest):
            arg = guest[index]
            if arg.get("kind") not in ("int", "enum", "bool") or arg.get("size") != type_["size"]:
                return [
                    finding(
                        "mismatch",
                        "WRAPPER_NARROW",
                        "guest and native narrow parameter widths or kinds disagree",
                        path,
                        expected=arg.get("size"),
                        actual=type_["size"],
                    )
                ]
            if (arg["kind"] == "bool") != (type_["kind"] == "bool") or (
                arg.get("signed") is not None
                and type_.get("signed") is not None
                and arg["signed"] != type_["signed"]
            ):
                return [
                    finding(
                        "unverified",
                        "WRAPPER_NARROW",
                        "narrow arguments differ in signedness or Boolean interpretation",
                        path,
                        expected=arg.get("spelling"),
                        actual=type_.get("spelling"),
                    )
                ]
        if (
            reg.get("target") in ("x86_64-pc-linux-gnu", "x86_64-unknown-linux-gnu")
            and pointer_size == 8
        ):
            return []
        return [
            finding(
                "unverified",
                "WRAPPER_NARROW",
                "narrow native integers are supported only on Linux x86-64",
                path,
            )
        ]
    if actual is None:
        return [
            finding(
                "unverified",
                "WRAPPER_TYPE",
                "native type requires an explicit ABI model",
                path=path,
            )
        ]
    return [
        finding(
            "mismatch",
            "WRAPPER_TYPE",
            f"expected {wasm_type}, found {actual}",
            path=path,
            expected=wasm_type,
            actual=actual,
        )
    ]


def _check_result(type_, results, code, pointer_size):
    if len(results) > 1:
        return [
            finding(
                "unverified", "WRAPPER_TYPE", "multiple result ABI is not modeled", path="result"
            )
        ]
    expected = results[0] if results else "void"
    actual = _scalar(type_)
    matches = (
        type_["kind"] == "int" and type_.get("size") == pointer_size
        if code == "r"
        else actual == expected
    )
    if matches:
        return []
    return [
        finding(
            "mismatch" if actual is not None else "unverified",
            "WRAPPER_TYPE",
            f"expected return {expected}, found {actual or type_.get('spelling', 'unknown')}",
            path="result",
        )
    ]


def check_wrapper(registration, import_=None):
    """Check signature, linked Wasm type and native wrapper independently.

    Missing signatures use the direct scalar ABI. They do not enable WAMR's
    automatic app-offset conversion. Raw bodies remain unverified.
    """
    reg = registration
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
        return rows + [finding("mismatch", "SIGNATURE", str(exc))]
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
    guest = ((import_ or {}).get("guest") or {}).get("params", [])
    for index, (type_, wasm_type, code) in enumerate(zip(native_params, expected["params"], codes)):
        if (uncertain_refs and code == "r") or (unresolved and wasm_type == "externref"):
            continue
        if unresolved and wasm_type == "i32" and type_.get("kind") == "pointer":
            continue  # A conversion might apply. Its signature is unknown.
        rows.extend(_check_parameter(type_, wasm_type, code, pointer_size, reg, index, guest))
    if not (
        (uncertain_refs and shape["result_code"] == "r")
        or (unresolved and expected["results"] == ["externref"])
    ):
        rows.extend(_check_result(result, expected["results"], shape["result_code"], pointer_size))
    return rows
