"""Classify guest memory roles and check their compiler-derived evidence."""

from ..compiler.path_mapping import source_position
from ..reporting.findings import finding
from .compare import compare_record

SCALAR_KINDS = {"int", "float", "enum", "bool"}


def _scalar_record(typ, endian):
    """Give a scalar pointee the same comparison rules as a record field."""
    return {
        "size": typ.get("size"),
        "align": typ.get("align"),
        "endian": endian,
        "fields": [{"name": "value", "offset": 0, "type": typ}],
    }


def _codes(signature):
    if not isinstance(signature, str) or ")" not in signature:
        return []
    return list(signature[1 : signature.index(")")])


def _check_length(mapping, index, codes, native, guest, add):
    """Validate byte lengths and element counts against both declarations."""
    path = f"param[{index}]"
    if codes[index + 1 : index + 2] == ["~"] and (
        "count_param" in mapping or mapping.get("length_param", index + 1) != index + 1
    ):
        add("mismatch", "MEMORY_LENGTH", path, "WAMR *~ uses the next argument as a byte length")

    for key, unit in (("length_param", "bytes"), ("count_param", "elements")):
        if key not in mapping:
            continue
        length = mapping[key]
        if (
            type(length) is not int
            or length == index
            or not 0 <= length < min(len(native), len(guest))
            or any(
                t.get("kind") not in ("int", "enum") or t.get("size") != 4
                for t in (native[length], guest[length])
            )
        ):
            add("mismatch", "MEMORY_LENGTH", path, f"Invalid {key}")
        if mapping.get("units") != unit:
            add("mismatch", "MEMORY_LENGTH", path, f"{key} requires {unit} units")


def _byte_pointer(typ, allow_void):
    pointee = typ.get("pointee", {})
    if typ.get("kind") != "pointer":
        return False
    return (allow_void and pointee.get("kind") == "void") or (
        pointee.get("kind") == "int" and pointee.get("size") == 1
    )


def _roles(nparams, gparams, codes, evidence):
    """Use compiler body observations and WAMR byte-length signatures.

    Conflicting observations remain unresolved. Typed record and scalar
    declarations always retain their layout checks.
    """
    observations = {}
    for item in evidence:
        if "param" in item and item.get("kind") != "typed_reinterpretation":
            observations.setdefault(item["param"], []).append(item)
    result = {}
    for index, (nt, gt) in enumerate(zip(nparams, gparams)):
        mapping = None
        if codes[index : index + 2] == ["*", "~"] and all(_byte_pointer(t, True) for t in (nt, gt)):
            mapping = {"kind": "buffer", "length_param": index + 1, "units": "bytes"}
        candidates = observations.get(index, [])
        if any(c.get("kind") == "record_cast" for c in candidates):
            # A byte length alone cannot supersede a typed access.
            mapping = None
        if candidates and all(c == candidates[0] for c in candidates):
            candidate = candidates[0]
            kind = candidate.get("kind")
            if kind == "buffer" and all(_byte_pointer(t, True) for t in (nt, gt)):
                mapping = candidate
            elif kind == "unused_pointer" and all(t.get("kind") == "pointer" for t in (nt, gt)):
                mapping = candidate
            elif kind == "opaque_handle" and all(
                t.get("kind") == "pointer" and t.get("pointee", {}).get("kind") == "void"
                for t in (nt, gt)
            ):
                mapping = candidate
            elif kind == "record_array" and all(
                t.get("pointee", {}).get("kind") == "record" for t in (nt, gt)
            ):
                mapping = candidate
            elif (
                kind == "offset"
                and nt.get("kind") == "int"
                and nt.get("size") == 4
                and gt.get("kind") == "pointer"
                and gt.get("size") == 4
            ):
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
    evidence = (native or {}).get("memory_evidence", [])
    mappings = _roles(native_params, guest_params, codes, evidence)

    def add(status, code, path, message, **extra):
        findings.append(finding(status, code, message, path=path, **extra))

    def compare_scalars(guest_type, native_type, path):
        findings.extend(
            compare_record(
                _scalar_record(guest_type, guest_unit.get("endian")),
                _scalar_record(native_type, native_unit.get("endian")),
                path,
            )
        )

    def compare_records(guest_record, native_record, path, index):
        if guest_record is None or native_record is None:
            add(
                "unverified", "MEMORY_EVIDENCE", path, "Record declaration unavailable or ambiguous"
            )
            return
        # Accept a guest pointer as an offset only where this wrapper translates it.
        uses = {}
        for item in evidence:
            if item.get("offset_param") == index and item["record"] == native_record["id"]:
                uses.setdefault(item["offset_field"], set()).add(item.get("offset_use"))
        offsets = {name for name, kinds in uses.items() if kinds != {"write"}}
        incomplete = {
            name
            for name in offsets
            if "conversion" not in uses[name] or uses[name] & {"write", "incomplete"}
        }
        findings.extend(
            compare_record(
                guest_record,
                native_record,
                path,
                native_records=native_records,
                guest_records=guest_records,
                offset_fields=offsets,
                incomplete_offsets=incomplete,
                checked=checked,
            )
        )

    result = (guest_function or {}).get("result", {})
    if result.get("kind") == "pointer":
        native_result = (native or {}).get("result", {})
        pointee = result.get("pointee", {})
        byte_result = (
            pointee.get("kind") == "void"
            or pointee.get("kind") == "int"
            and pointee.get("size") == 1
        )
        offset_result = any(e.get("kind") == "result_offset" for e in evidence)
        if not (
            offset_result
            and byte_result
            and result.get("size") == 4
            and native_result.get("kind") == "int"
            and native_result.get("size") == 4
        ):
            add(
                "unverified",
                "MEMORY_ROLE",
                "result",
                "Returned guest address needs a supported offset model",
            )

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
            add(
                "unverified",
                "MEMORY_EVIDENCE",
                path,
                "Both native and guest declarations are required",
            )
            continue
        if gt.get("variadic_buffer"):
            if code != "*" or not _byte_pointer(nt, allow_void=True):
                add(
                    "mismatch",
                    "MEMORY_ROLE",
                    path,
                    "wasm32 variadic arguments require a converted byte buffer",
                )
            continue
        if (
            guest_function.get("raw_import")
            and code in ("*", "$")
            and nk == "pointer"
            and gk == "int"
            and gt.get("size") == 4
        ):
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "Raw import bypasses the recognized typed facades"
                if guest_function.get("facade_bypassed")
                else "Raw i32 import has no typed facade for this pointer",
            )
            continue
        # A registration converting an i32 offset into a data pointer requires
        # the guest declaration to establish a pointer role too.
        if code in ("*", "$") and (nk != "pointer" or gk != "pointer"):
            add(
                "mismatch",
                "MEMORY_ROLE",
                path,
                "Converted pointer signature disagrees with declaration role",
            )
            continue
        if code == "$" and not all(_byte_pointer(t, False) for t in (nt, gt)):
            add(
                "mismatch",
                "MEMORY_ROLE",
                path,
                "String conversion requires byte-compatible pointers",
            )
            continue
        casts = [
            e
            for e in evidence
            if e.get("kind") in ("record_cast", "unresolved_cast") and e.get("param") == index
        ]
        if any(e["kind"] == "unresolved_cast" for e in casts):
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "Native typed access has conflicting or incomplete evidence",
            )
            continue
        if any(
            e.get("kind") == "typed_reinterpretation" and e.get("param") == index for e in evidence
        ):
            # Continue the declared comparison so confirmed mismatches survive.
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "The wrapper or its helper reinterprets a typed native pointer",
            )
        kind = mapping.get("kind")
        if mapping:
            _check_length(mapping, index, codes, native_params, guest_params, add)
        if kind == "unused_pointer":
            add(
                "verified",
                "UNUSED_POINTER",
                path,
                "Native wrapper does not access this pointee in the selected configuration",
            )
            continue
        if kind == "opaque_handle":
            continue
        if kind == "offset":
            gp, observed = gt.get("pointee", {}), mapping.get("native_type", {})
            if gp.get("kind") == "record" and observed.get("kind") == "record":
                compare_records(
                    guest_records.get(gp.get("record")),
                    native_records.get(observed.get("record")),
                    path,
                    index,
                )
            elif gp.get("kind") in SCALAR_KINDS and observed.get("kind") in SCALAR_KINDS:
                compare_scalars(gp, observed, path)
            else:
                add("unverified", "MEMORY_EVIDENCE", path, "Typed offset pointee unavailable")
            continue
        if kind == "buffer" or (code == "$" and not casts):
            continue
        if nk != "pointer" or gk != "pointer":
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "Integer pointer facade has no observed typed address conversion",
            )
            continue
        np, gp = nt.get("pointee", {}), gt.get("pointee", {})
        if (
            _byte_pointer(nt, allow_void=True)
            and gp.get("kind") in SCALAR_KINDS | {"record"}
            and (casts or not all(_byte_pointer(t, False) for t in (nt, gt)))
        ):
            if len(casts) != 1:
                add(
                    "unverified",
                    "MEMORY_ROLE",
                    path,
                    "Erased native pointee has no single observed type",
                )
                continue
            observed = casts[0]["native_type"]
            if gp.get("kind") in SCALAR_KINDS or observed.get("kind") in SCALAR_KINDS:
                if all(t.get("kind") in SCALAR_KINDS for t in (gp, observed)):
                    compare_scalars(gp, observed, path)
                else:
                    add(
                        "mismatch",
                        "MEMORY_ROLE",
                        path,
                        "Guest and inferred native pointee categories disagree",
                    )
                continue
            native_record = native_records.get(observed.get("record"))
            guest_record = guest_records.get(gp.get("record"))
            if native_record and guest_record:
                if native_record.get("name") != guest_record.get("name") or (
                    native_record.get("location")
                    and guest_record.get("location")
                    and source_position(native_unit, native_record["location"])
                    != source_position(guest_unit, guest_record["location"])
                ):
                    add(
                        "warning",
                        "PRIVATE_RECORD_COPY",
                        path,
                        "Erased native pointer uses a separate record definition",
                        native_location=native_record.get("location"),
                        guest_location=guest_record.get("location"),
                    )
                compare_records(guest_record, native_record, path, index)
            else:
                add("unverified", "MEMORY_EVIDENCE", path, "Inferred record definition unavailable")
            continue
        if not kind and "void" in (np.get("kind"), gp.get("kind")):
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "Erased pointee has no usable C type or observed memory role",
            )
        elif np.get("kind") == "record" or gp.get("kind") == "record":
            if np.get("kind") != "record" or gp.get("kind") != "record":
                add("mismatch", "MEMORY_ROLE", path, "Guest and native pointee categories disagree")
                continue
            native_record = native_records.get(np.get("record"))
            spelling = " ".join(
                part
                for part in np.get("spelling", "").split()
                if part not in ("const", "volatile", "restrict")
            )
            if (
                kind == "record_array"
                and native_record
                and mapping.get("native")
                not in (spelling, native_record.get("name"), native_record.get("spelling"))
            ):
                add(
                    "unverified",
                    "MEMORY_EVIDENCE",
                    path,
                    "Validation element type differs from the wrapper pointee",
                )
                continue
            compare_records(guest_records.get(gp.get("record")), native_record, path, index)
        elif np.get("kind") in SCALAR_KINDS and gp.get("kind") in SCALAR_KINDS:
            compare_scalars(gp, np, path)
        else:
            add("unverified", "MEMORY_ROLE", path, "Unsupported C pointee type")
    return findings, checked
