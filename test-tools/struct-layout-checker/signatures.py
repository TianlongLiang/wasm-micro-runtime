"""WAMR signature grammar and target-specific native calling conventions."""
from report import finding


def feature_enabled(features, name, macro):
    value = features.get(name, features.get(macro, False))
    return value not in (False, None, 0, "0", "OFF", "false")


def decode(signature, features=None):
    """Decode one complete signature, retaining absent and empty states.

    ``codes`` has one item per guest argument. A length marker therefore
    occupies its own argument position, just as in wasm_native.c.
    """
    features = features or {}
    if signature is None or signature == "":
        return {"state": "null" if signature is None else "empty",
                "params": [], "results": [], "codes": [], "result_code": None}
    if not isinstance(signature, str) or not signature.startswith("(") or ")" not in signature:
        raise ValueError("signature requires a parenthesized argument list")
    args, result = signature[1:].split(")", 1)
    numeric = {"i": "i32", "I": "i64", "f": "f32", "F": "f64"}
    if feature_enabled(features, "reference_types", "WASM_ENABLE_REF_TYPES"):
        if "r" in args + result and feature_enabled(features, "gc", "WASM_ENABLE_GC"):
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
    return {"state": "present", "params": params,
            "results": [numeric[result]] if result else [],
            "codes": list(args), "result_code": result or None}


def _env(type_):
    return type_.get("kind") == "pointer" and (
        type_.get("spelling", "") == "wasm_exec_env_t"
        or type_.get("canonical", "") in ("struct WASMExecEnv *", "WASMExecEnv *")
        or type_.get("pointee", {}).get("spelling", "") in ("struct WASMExecEnv", "WASMExecEnv"))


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
    pairs = [(f"param[{i}]", t, actual) for i, (t, actual)
             in enumerate(zip(fn["params"], imp["params"]))]
    pairs.append(("result", fn["result"], next(iter(imp["results"]), "void")))
    errors = []
    for path, typ, actual in pairs:
        kind, size = typ["kind"], typ.get("size")
        expected = _scalar(typ)
        if (kind == "pointer" and size == 4) or (kind in ("enum", "int", "bool") and size in (1, 2)):
            expected = "i32"
        if not expected:
            errors.append(finding("unverified", "GUEST_ABI", f"unsupported {kind} lowering", path))
        elif actual != expected:
            errors.append(finding("mismatch", "GUEST_TYPE", f"declaration {expected}, linked {actual}", path))
    return errors


def _narrow_allowed(reg, profile, type_, position):
    for rule in profile.get("narrow", []):
        if (rule.get("module") == reg["module"] and rule.get("field") == reg["field"]
                and rule.get("param") == position and rule.get("size") == type_.get("size")
                and rule.get("reason")):
            return True
    return False


def _check_import(shape, import_):
    """Check linked vectors even when no C declaration is available."""
    rows = []
    for key, path in (("params", "param"), ("results", "result")):
        actual = import_[key]
        for index, value in enumerate(actual):
            if value not in ("i32", "i64", "f32", "f64", "externref"):
                rows.append(finding("unverified", "IMPORT_ABI", f"unsupported Wasm type {value}",
                                    path=f"param[{index}]" if key == "params" else path))
        if shape["state"] != "present":
            continue
        if len(import_["results"]) > 1:
            continue
        expected = shape[key]
        if len(expected) != len(actual):
            rows.append(finding("mismatch", "IMPORT_TYPE",
                                f"{path} arity expected {len(expected)}, found {len(actual)}", path=path))
        for index, (left, right) in enumerate(zip(expected, actual)):
            if left != right:
                rows.append(finding("mismatch", "IMPORT_TYPE", f"expected {left}, found {right}",
                                    path=f"param[{index}]" if key == "params" else path,
                                    expected=left, actual=right))
    if shape["state"] == "present" and len(import_["results"]) > 1:
        rows.append(finding("unverified", "IMPORT_TYPE", "multiple Wasm results require an explicit ABI model", path="result"))
    return rows


def _check_raw(params, result):
    rows = []
    if len(params) != 1:
        rows.append(finding("mismatch", "WRAPPER_TYPE", "raw wrapper requires one uint64_t pointer after exec_env"))
    else:
        pointer, pointee = params[0], params[0].get("pointee", {})
        if not (pointer["kind"] == "pointer" and pointee.get("kind") == "int"
                and pointee.get("size") == 8 and pointee.get("signed") is not True):
            rows.append(finding("mismatch", "WRAPPER_TYPE", "raw arguments must be uint64_t *", path="param[0]"))
    if result["kind"] != "void":
        rows.append(finding("mismatch", "WRAPPER_TYPE", "raw wrapper must return void", path="result"))
    rows.append(finding("unverified", "RAW_ARGUMENTS", "raw slot unpacking and return packing require a reviewed contract"))
    return rows


def _check_parameter(type_, wasm_type, code, pointer_size, reg, profile, index):
    path = f"param[{index}]"
    if code in ("*", "$"):
        if type_["kind"] != "pointer":
            return [finding("mismatch", "WRAPPER_TYPE", "converted pointer requires a native pointer", path=path)]
        pointee = type_.get("pointee", {})
        if code == "$" and not (pointee.get("kind") == "int" and pointee.get("size") == 1):
            return [finding("mismatch", "WRAPPER_TYPE", "string conversion requires a byte character pointer", path=path)]
        return []
    if code == "r":
        if type_["kind"] != "int" or type_.get("size") != pointer_size:
            return [finding("mismatch", "WRAPPER_TYPE", "externref requires a pointer-width integer", path=path)]
        return []
    actual = _scalar(type_)
    if actual == wasm_type:
        return []
    if type_["kind"] in ("int", "enum", "bool") and type_.get("size") in (1, 2) and wasm_type == "i32":
        return [] if _narrow_allowed(reg, profile, type_, index) else [finding(
            "unverified", "WRAPPER_NARROW", "narrow native integer needs a reviewed target promotion rule", path=path)]
    if actual is None:
        return [finding("unverified", "WRAPPER_TYPE", "native type requires an explicit ABI model", path=path)]
    return [finding("mismatch", "WRAPPER_TYPE", f"expected {wasm_type}, found {actual}",
                    path=path, expected=wasm_type, actual=actual)]


def _check_result(type_, results, code, pointer_size):
    if len(results) > 1:
        return [finding("unverified", "WRAPPER_TYPE", "multiple result ABI is not modeled", path="result")]
    expected = results[0] if results else "void"
    actual = _scalar(type_)
    matches = (type_["kind"] == "int" and type_.get("size") == pointer_size
               if code == "r" else actual == expected)
    if matches:
        return []
    return [finding("mismatch" if actual is not None else "unverified", "WRAPPER_TYPE",
                    f"expected return {expected}, found {actual or type_.get('spelling', 'unknown')}", path="result")]


def check_wrapper(registration, profile, import_=None):
    """Check signature, linked Wasm type and native wrapper independently.

    Missing signatures use the direct scalar ABI. They do not enable WAMR's
    automatic app-offset conversion. Raw bodies remain unverified.
    """
    reg = registration
    rows = []
    function = reg.get("function")
    if function is None:
        rows.append(finding("unverified", "WRAPPER_MISSING", "registered function declaration is unresolved"))
    elif not function["defined"]:
        rows.append(finding("unverified", "WRAPPER_DEFINITION", "registered wrapper definition is outside the extracted build inputs"))
    if reg.get("signature_state") == "unresolved" or reg.get("signature_known") is False:
        return rows + [finding("unverified", "SIGNATURE_UNRESOLVED", "signature expression is unresolved and cannot be treated as NULL")]
    features = {**profile.get("features", {}), **reg.get("features", {})}
    try:
        shape = decode(reg.get("signature"), features)
    except ValueError as exc:
        status = "unverified" if "GC reference" in str(exc) else "mismatch"
        return rows + [finding(status, "SIGNATURE", str(exc))]
    if import_ is not None:
        rows.extend(_check_import(shape, import_))
    if function is None:
        return rows
    if function.get("calling_convention", "c") != "c":
        rows.append(finding("unverified", "WRAPPER_ABI", "native calling convention is unsupported"))
    params, result = function["params"], function["result"]
    if not params or not _env(params[0]):
        rows.append(finding("mismatch", "WRAPPER_ENV", "first native parameter must be wasm_exec_env_t", path="environment"))
    if function["variadic"]:
        rows.append(finding("unverified", "WRAPPER_VARIADIC", "variadic native ABI is not modeled"))
    native_params = params[1:]
    if reg.get("mode", "normal") == "raw":
        return rows + _check_raw(native_params, result)
    present = shape["state"] == "present"
    expected = shape if present else import_
    if expected is None:
        return rows + [finding("unverified", "MISSING_SIGNATURE", "no signature or linked guest type supplies the call shape")]
    if len(native_params) != len(expected["params"]):
        rows.append(finding("mismatch", "WRAPPER_TYPE", f"native arity expected {len(expected['params'])}, found {len(native_params)}", path="param"))
    pointer_size = params[0].get("size") if params else None
    codes = shape["codes"] if present else [None] * len(expected["params"])
    for index, (type_, wasm_type, code) in enumerate(zip(native_params, expected["params"], codes)):
        rows.extend(_check_parameter(type_, wasm_type, code, pointer_size, reg, profile, index))
    rows.extend(_check_result(result, expected["results"], shape["result_code"], pointer_size))
    return rows
