"""Classify guest memory roles and check their compiler-derived evidence."""
from .compare import compare_record
from .report import finding


SCALAR_KINDS = {"int", "float", "enum", "bool"}


def _scalar_record(typ, endian):
    """Give a scalar pointee the same comparison rules as a record field."""
    return {"size": typ.get("size"), "align": typ.get("align"), "endian": endian,
            "fields": [{"name": "value", "offset": 0, "type": typ}]}


def _codes(signature):
    if not isinstance(signature, str) or ")" not in signature:
        return []
    return list(signature[1:signature.index(")")])


def _check_length(mapping, index, codes, native, guest, add):
    """Validate byte lengths and element counts against both declarations."""
    path = f"param[{index}]"
    if codes[index + 1:index + 2] == ["~"] and (
            "count_param" in mapping or mapping.get("length_param", index + 1) != index + 1):
        add("mismatch", "MEMORY_LENGTH", path, "WAMR *~ uses the next argument as a byte length")

    for key, unit in (("length_param", "bytes"), ("count_param", "elements")):
        if key not in mapping:
            continue
        length = mapping[key]
        if (type(length) is not int or length == index or not 0 <= length < min(len(native), len(guest))
                or any(t.get("kind") not in ("int", "enum") or t.get("size") != 4
                       for t in (native[length], guest[length]))):
            add("mismatch", "MEMORY_LENGTH", path, f"Invalid {key}")
        if mapping.get("units") != unit:
            add("mismatch", "MEMORY_LENGTH", path, f"{key} requires {unit} units")


def _byte_pointer(typ, allow_void):
    pointee = typ.get("pointee", {})
    if typ.get("kind") != "pointer":
        return False
    return ((allow_void and pointee.get("kind") == "void")
            or (pointee.get("kind") == "int" and pointee.get("size") == 1))


def _roles(registration, guest_function):
    """Use compiler body observations and WAMR byte-length signatures.

    Conflicting observations remain unresolved. Typed record and scalar
    declarations always retain their layout checks.
    """
    native = registration.get("function") or {}
    nparams = native.get("params", [])[1:]
    gparams = (guest_function or {}).get("params", [])
    codes = _codes(registration.get("signature"))
    observations = {}
    for evidence in native.get("memory_evidence", []):
        if "param" in evidence:
            observations.setdefault(evidence["param"], []).append(evidence)
    result = {}
    for index, (nt, gt) in enumerate(zip(nparams, gparams)):
        mapping = None
        if (codes[index:index + 2] == ["*", "~"]
                and all(_byte_pointer(t, True) for t in (nt, gt))):
            mapping = {"kind": "buffer", "length_param": index + 1, "units": "bytes"}
        candidates = observations.get(index, [])
        if candidates and all(c == candidates[0] for c in candidates):
            candidate = candidates[0]
            kind = candidate.get("kind")
            if kind == "buffer" and all(_byte_pointer(t, True) for t in (nt, gt)):
                mapping = candidate
            elif kind == "opaque_handle" and all(
                    t.get("kind") == "pointer" and t.get("pointee", {}).get("kind") == "void"
                    for t in (nt, gt)):
                mapping = candidate
            elif kind == "record_array" and all(
                    t.get("pointee", {}).get("kind") == "record" for t in (nt, gt)):
                mapping = candidate
            elif (kind == "offset" and nt.get("kind") == "int" and nt.get("size") == 4
                  and gt.get("kind") == "pointer" and gt.get("size") == 4):
                mapping = candidate
        if mapping:
            result[index] = mapping
    return result


def check_memory(registration, guest_function, native_unit, guest_unit):
    """Compare C declarations using pointer roles observed in the wrapper.

    A role describes representation and never proves bounds or lifetime.
    """
    findings, checked = [], []
    native_records = {r["id"]: r for r in native_unit.get("records", [])}
    guest_records = {r["id"]: r for r in guest_unit.get("records", [])}
    native = registration.get("function")
    native_params = native.get("params", [])[1:] if native else []
    guest_params = guest_function.get("params", []) if guest_function else []
    codes = _codes(registration.get("signature"))
    mappings = _roles(registration, guest_function)

    def add(status, code, path, message, **extra):
        findings.append(finding(status, code, message, path=path, **extra))

    def compare_scalars(guest_type, native_type, path):
        findings.extend(compare_record(
            _scalar_record(guest_type, guest_unit.get("endian")),
            _scalar_record(native_type, native_unit.get("endian")), path))

    def compare_records(guest_record, native_record, path):
        if guest_record is None or native_record is None:
            add("unverified", "MEMORY_EVIDENCE", path,
                "Record declaration unavailable or ambiguous")
            return
        # Accept a guest pointer as an offset only where this wrapper translates it.
        offsets = {e["offset_field"] for e in native.get("memory_evidence", [])
                   if "offset_field" in e and e["record"] == native_record["id"]}
        differences = compare_record(guest_record, native_record, path,
                                     native_records=native_records, guest_records=guest_records,
                                     offset_fields=offsets)
        findings.extend(differences)
        if not any(f["status"] == "unverified" for f in differences):
            checked.append({"path": path, "guest": guest_record.get("name"),
                            "native": native_record.get("name"),
                            "guest_size": guest_record.get("size"),
                            "native_size": native_record.get("size")})

    result = (guest_function or {}).get("result", {})
    if result.get("kind") == "pointer":
        native_result = (native or {}).get("result", {})
        pointee = result.get("pointee", {})
        byte_result = (pointee.get("kind") == "void" or
                       pointee.get("kind") == "int" and pointee.get("size") == 1)
        offset_result = any(e.get("kind") == "result_offset"
                            for e in (native or {}).get("memory_evidence", []))
        if not (offset_result and byte_result and result.get("size") == 4
                and native_result.get("kind") == "int" and native_result.get("size") == 4):
            add("unverified", "MEMORY_ROLE", "result", "Returned guest address needs a supported offset model")

    count = max(len(native_params), len(guest_params), len(codes))
    for index in range(count):
        path = f"param[{index}]"
        nt = native_params[index] if index < len(native_params) else {}
        gt = guest_params[index] if index < len(guest_params) else {}
        code = codes[index] if index < len(codes) else None
        mapping = mappings.get(index, {})
        nk, gk = nt.get("kind"), gt.get("kind")
        if not mapping and nk != "pointer" and gk != "pointer" and code not in ("*", "$"):
            continue
        if not native or not guest_function or not nt or not gt:
            add("unverified", "MEMORY_EVIDENCE", path, "Both native and guest declarations are required")
            continue
        # A registration converting an i32 offset into a data pointer requires
        # the guest declaration to establish a pointer role too.
        if code in ("*", "$") and (nk != "pointer" or gk != "pointer"):
            add("mismatch", "MEMORY_ROLE", path, "Converted pointer signature disagrees with declaration role")
            continue
        kind = mapping.get("kind")
        if mapping:
            _check_length(mapping, index, codes, native_params, guest_params, add)
        if kind == "opaque_handle":
            continue
        if kind == "offset":
            gp, observed = gt.get("pointee", {}), mapping.get("native_type", {})
            if gp.get("kind") == "record" and observed.get("kind") == "record":
                compare_records(guest_records.get(gp.get("record")),
                                native_records.get(observed.get("record")), path)
            elif gp.get("kind") in SCALAR_KINDS and observed.get("kind") in SCALAR_KINDS:
                compare_scalars(gp, observed, path)
            else:
                add("unverified", "MEMORY_EVIDENCE", path, "Typed offset pointee unavailable")
            continue
        if kind == "buffer" or code == "$":
            if not all(_byte_pointer(t, allow_void=kind == "buffer") for t in (nt, gt)):
                add("mismatch", "MEMORY_ROLE", path, "Buffer or string requires byte-compatible pointers")
            continue
        if nk != "pointer" or gk != "pointer":
            add("unverified", "MEMORY_ROLE", path,
                "Integer pointer facade has no observed typed address conversion")
            continue
        np, gp = nt.get("pointee", {}), gt.get("pointee", {})
        if not kind and "void" in (np.get("kind"), gp.get("kind")):
            add("unverified", "MEMORY_ROLE", path,
                "Erased pointee has no usable C type or observed memory role")
        elif np.get("kind") == "record" or gp.get("kind") == "record":
            if np.get("kind") != "record" or gp.get("kind") != "record":
                add("mismatch", "MEMORY_ROLE", path, "Guest and native pointee categories disagree")
                continue
            native_record = native_records.get(np.get("record"))
            spelling = " ".join(part for part in np.get("spelling", "").split()
                                if part not in ("const", "volatile", "restrict"))
            if kind == "record_array" and native_record and mapping.get("native") not in (
                    spelling, native_record.get("name"), native_record.get("spelling")):
                add("unverified", "MEMORY_EVIDENCE", path,
                    "Validation element type differs from the wrapper pointee")
                continue
            compare_records(guest_records.get(gp.get("record")), native_record, path)
        elif np.get("kind") in SCALAR_KINDS and gp.get("kind") in SCALAR_KINDS:
            compare_scalars(gp, np, path)
        else:
            add("unverified", "MEMORY_ROLE", path,
                "Unsupported C pointee type")
    return findings, checked
