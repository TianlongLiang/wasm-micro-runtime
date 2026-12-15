"""Classify guest memory roles and check their compiler-derived evidence."""
from compare import compare_record
from report import finding


SCALAR_KINDS = {"int", "float", "enum", "bool"}
CONTRACT_KINDS = {"record", "record_array", "scalar", "buffer", "string",
                  "opaque_handle", "offset", "translated"}


def _scalar_record(typ, endian):
    """Give a scalar pointee the same comparison rules as a record field."""
    return {"size": typ.get("size"), "align": typ.get("align"), "endian": endian,
            "fields": [{"name": "value", "offset": 0, "type": typ}]}


def _codes(signature):
    if not isinstance(signature, str) or ")" not in signature:
        return []
    return list(signature[1:signature.index(")")])


def _record(typ, records, explicit=None):
    if typ.get("kind") == "pointer":
        typ = typ.get("pointee", {})
    if typ.get("kind") == "record":
        result = records.get(typ.get("record"))
        if result is not None:
            declared = " ".join(part for part in typ.get("spelling", "").split()
                                if part not in ("const", "volatile", "restrict"))
            if explicit and explicit not in (declared, result["id"], result["name"], result.get("spelling")):
                return None
            return result
    if explicit:
        matches = [r for r in records.values()
                   if explicit in (r["id"], r["name"], r.get("spelling"))]
        if len(matches) == 1:
            return matches[0]
    return None


def _check_length(mapping, index, codes, native, guest, add):
    """Validate byte lengths and element counts against both declarations."""
    path = f"param[{index}]"
    if codes[index + 1:index + 2] == ["~"] and (
            "count_param" in mapping or mapping.get("length_param", index + 1) != index + 1):
        add("mismatch", "CONTRACT_LENGTH", path, "WAMR *~ uses the next argument as a byte length")

    for key, unit in (("length_param", "bytes"), ("count_param", "elements")):
        if key not in mapping:
            continue
        length = mapping[key]
        if (type(length) is not int or length == index or not 0 <= length < min(len(native), len(guest))
                or any(t.get("kind") not in ("int", "enum") or t.get("size") != 4
                       for t in (native[length], guest[length]))):
            add("mismatch", "CONTRACT_LENGTH", path, f"Invalid {key}")
        if mapping.get("units") != unit:
            add("mismatch", "CONTRACT_LENGTH", path, f"{key} requires {unit} units")
    if mapping.get("kind") == "record_array" and "count_param" not in mapping:
        add("unverified", "CONTRACT_LENGTH", path, "Record array needs an element count")
    if mapping.get("kind") == "buffer" and "length_param" not in mapping:
        add("unverified", "CONTRACT_LENGTH", path, "Buffer needs a byte length")


def _byte_pointer(typ, allow_void):
    pointee = typ.get("pointee", {})
    if typ["kind"] != "pointer":
        return False
    return ((allow_void and pointee.get("kind") == "void")
            or (pointee.get("kind") == "int" and pointee.get("size") == 1))


def check_memory(registration, guest_function, profile, native_records, guest_records):
    """Return findings and optional C guards for a selected native binding.

    The caller must validate guest build provenance before using these facts.
    A buffer contract describes representation and never certifies runtime
    bounds, lifetime, or the behavior of a translation function.
    """
    findings, guards = [], []
    native = registration.get("function")
    native_params = native.get("params", [])[1:] if native else []
    guest_params = guest_function.get("params", []) if guest_function else []
    codes = _codes(registration.get("signature"))
    mappings = {}

    def add(status, code, path, message, **extra):
        findings.append(finding(status, code, message, path=path, **extra))

    def compare_scalars(guest_type, native_type, path):
        findings.extend(compare_record(
            _scalar_record(guest_type, profile.get("guest_endian")),
            _scalar_record(native_type, profile.get("native_endian")), {"path": path}))

    def compare_records(guest_record, native_record, mapping, path):
        if guest_record is None or native_record is None:
            add("unverified", "MEMORY_EVIDENCE", path,
                "Mapped record declaration missing, ambiguous, or inconsistent")
            return
        contract = {**mapping, "native_records": native_records,
                    "guest_records": guest_records, "path": path}
        differences = compare_record(guest_record, native_record, contract)
        findings.extend(differences)
        if not any(f["status"] == "unverified" for f in differences):
            guards.append({"record": native_record, "guest": guest_record,
                           "contract": contract, "path": path})

    for mapping in profile.get("contracts", []):
        if (mapping["module"], mapping["field"]) != (registration["module"], registration["field"]):
            continue
        index = mapping["param"]
        if index in mappings:
            add("mismatch", "CONTRACT_PARAM", f"param[{index}]", "Duplicate parameter contracts")
        mappings[index] = mapping
        if (type(index) is not int or index < 0 or index >= len(native_params)
                or (guest_function and index >= len(guest_params))):
            add("mismatch", "CONTRACT_PARAM", "", "Contract parameter index is outside the declaration")

    if registration.get("mode") == "raw":
        add("unverified", "MEMORY_RAW", "", "Raw argument slot unpacking needs a supported adapter")
        return findings, guards

    if (guest_function or {}).get("result", {}).get("kind") == "pointer":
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
        if mapping and mapping.get("direction") not in (None, "in", "out", "inout"):
            add("mismatch", "CONTRACT_DIRECTION", path, "Unknown memory direction")
        kind = mapping.get("kind")
        if mapping:
            _check_length(mapping, index, codes, native_params, guest_params, add)
        if kind == "scalar" and any(t.get("pointee", {}).get("kind") not in
                                    SCALAR_KINDS for t in (nt, gt)):
            add("mismatch", "MEMORY_ROLE", path, "Scalar contract requires two scalar pointees")
            continue
        if kind and kind not in CONTRACT_KINDS:
            add("unverified", "CONTRACT_KIND", path, f"Unsupported memory role {kind!r}")
            continue
        if kind in ("opaque_handle", "offset"):
            if not mapping.get("reason"):
                add("unverified", "CONTRACT_MAPPING", path, "Manual handle or offset interpretation needs a review reason")
            if nk not in ("int", "pointer") or gk not in ("int", "pointer"):
                add("mismatch", "MEMORY_ROLE", path, "Handle/offset role requires integer or pointer declarations")
            if kind == "opaque_handle" and (nk == "pointer" or gk == "pointer"):
                np = nt.get("pointee", {})
                gp = gt.get("pointee", {})
                if np.get("kind") not in (None, "void") or gp.get("kind") not in (None, "void"):
                    add("unverified", "CONTRACT_MAPPING", path,
                        "Typed pointees cannot be hidden by an opaque handle contract")
            if kind == "offset" and mapping.get("native") and mapping.get("guest"):
                nr = _record(nt, native_records, mapping["native"])
                gr = _record(gt, guest_records, mapping["guest"])
                compare_records(gr, nr, mapping, path)
            elif kind == "offset":
                # An integer facade may transport a typed scalar pointer. The
                # mapping describes interpretation, but widths still need facts.
                gp = gt.get("pointee", {}) if gk == "pointer" else {}
                declared = mapping.get("native_type")
                observed = nt.get("pointee", {}) if nk == "pointer" else {}
                if observed.get("kind") not in (None, "void"):
                    declared = observed
                if not gp or not isinstance(declared, dict):
                    add("unverified", "MEMORY_EVIDENCE", path,
                        "Offset mapping needs native_type or record declarations")
                else:
                    compare_scalars(gp, declared, path)
            continue
        if kind == "translated":
            add("unverified", "CONTRACT_ADAPTER", path,
                "Translation behavior is outside direct layout equivalence")
            continue
        if kind in ("buffer", "string") or (not kind and code == "$"):
            if not all(_byte_pointer(t, allow_void=kind == "buffer") for t in (nt, gt)):
                add("mismatch", "MEMORY_ROLE", path, "Buffer or string requires byte-compatible pointers")
            continue
        if nk != "pointer" or gk != "pointer":
            add("unverified", "MEMORY_ROLE", path,
                "Integer facade requires a reviewed offset/handle mapping")
            continue
        np, gp = nt.get("pointee", {}), gt.get("pointee", {})
        if kind in ("record", "record_array") or np.get("kind") == "record" or gp.get("kind") == "record":
            if np.get("kind") != "record" or gp.get("kind") != "record":
                add("mismatch", "MEMORY_ROLE", path, "Record contract disagrees with pointee category")
                continue
            compare_records(_record(gp, guest_records, mapping.get("guest")),
                            _record(np, native_records, mapping.get("native")), mapping, path)
        elif kind == "scalar" or (np.get("kind") in SCALAR_KINDS and gp.get("kind") in SCALAR_KINDS):
            compare_scalars(gp, np, path)
        else:
            add("unverified", "MEMORY_ROLE", path,
                "Pointee role needs a buffer, handle, offset, or typed record contract")
    return findings, guards
