"""Classify guest memory roles and check their compiler-derived evidence."""

from ..reporting.findings import finding
from .compare import compare_record, separate_definitions
from .signatures import registration_signature

SCALAR_KINDS = {"int", "float", "enum", "bool"}


def _scalar_record(typ, endian):
    """Give a scalar pointee the same comparison rules as a record field."""
    return {
        "size": typ.get("size"),
        "align": typ.get("align"),
        "endian": endian,
        "fields": [{"name": "value", "offset": 0, "type": typ}],
    }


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


def _role(native, guest, codes, index, observations):
    """Use consistent body evidence before falling back to the *~ byte contract."""
    pair = native, guest
    byte_buffer = all(_byte_pointer(t, True) for t in pair)
    if observations and all(item == observations[0] for item in observations):
        item = observations[0]
        kind = item.get("kind")
        if kind == "buffer" and byte_buffer:
            return item
        if kind == "unused_pointer" and all(t.get("kind") == "pointer" for t in pair):
            return item
        if kind == "opaque_handle" and all(
            t.get("kind") == "pointer" and t.get("pointee", {}).get("kind") == "void" for t in pair
        ):
            return item
        if kind == "record_array" and all(
            t.get("pointee", {}).get("kind") == "record" for t in pair
        ):
            return item
        if (
            kind == "offset"
            and native.get("kind") == "int"
            and guest.get("kind") == "pointer"
            and native.get("size") == guest.get("size") == 4
        ):
            return item
    if (
        byte_buffer
        and codes[index : index + 2] == ["*", "~"]
        and not any(e.get("kind") == "record_cast" for e in observations)
    ):
        return {"kind": "buffer", "length_param": index + 1, "units": "bytes"}
    return {}


def _pointer_issue(native, guest, code, declaration, path):
    if not native or not guest:
        return finding(
            "unverified", "MEMORY_EVIDENCE", "Both native and guest declarations are required", path
        )
    if guest.get("variadic_buffer"):
        if code != "*" or not _byte_pointer(native, True):
            return finding(
                "mismatch",
                "MEMORY_ROLE",
                "wasm32 variadic arguments require a converted byte buffer",
                path,
            )
        return None
    if code not in ("*", "$"):
        return None
    if (
        declaration.get("raw_import")
        and native["kind"] == "pointer"
        and guest["kind"] == "int"
        and guest.get("size") == 4
    ):
        message = (
            "Raw import bypasses the recognized typed facades"
            if declaration.get("facade_bypassed")
            else "Raw i32 import has no typed facade for this pointer"
        )
        uses = declaration.get("untyped_import_uses", [])
        if uses:
            locations = dict.fromkeys(f"{use['caller']} at {use['location']}" for use in uses)
            message += ". Import referenced by " + ", ".join(locations)
        return finding("unverified", "MEMORY_ROLE", message, path)
    if native["kind"] != "pointer" or guest["kind"] != "pointer":
        return finding(
            "mismatch",
            "MEMORY_ROLE",
            "Converted pointer signature disagrees with declaration role",
            path,
        )
    if code == "$" and not all(_byte_pointer(t, False) for t in (native, guest)):
        return finding(
            "mismatch", "MEMORY_ROLE", "String conversion requires byte-compatible pointers", path
        )
    return None


def _matches_element(mapping, pointee, record):
    spelling = " ".join(
        part
        for part in pointee.get("spelling", "").split()
        if part not in ("const", "volatile", "restrict")
    )
    return mapping.get("native") in (spelling, record.get("name"), record.get("spelling"))


def _merge_accesses(items, records):
    """Combine evidence for a type, retaining in-place and unresolved uses."""
    grouped, other = {}, []
    for item in items:
        typ = item.get("native_type")
        if not typ or item["kind"] not in ("record_cast", "unresolved_cast"):
            other.append(item)
            continue
        record = typ.get("record")
        # Typedefs and qualification can change spelling without changing
        # the record declaration. Equal size alone never pairs two types.
        key = (typ["kind"], record or typ.get("canonical", typ.get("spelling")))
        value = dict(item)
        if value.get("copy") and not value.get("copy_complete"):
            size = records.get(record, {}).get("size") if record else typ.get("size")
            value["copy_complete"] = isinstance(size, int) and size == value.get("copy_bytes")
        old = grouped.get(key)
        if old is None:
            grouped[key] = value
            continue
        if value["kind"] == "unresolved_cast":
            old.update({k: value[k] for k in ("kind", "helper", "access_location") if k in value})
        old["copy"] = bool(old.get("copy") and value.get("copy"))
        old["copy_complete"] = bool(old.get("copy_complete") or value.get("copy_complete"))
        old["copy_invalid_extent"] = bool(
            old.get("copy_invalid_extent") or value.get("copy_invalid_extent")
        )
    return other + list(grouped.values())


def check_memory(registration, guest_function, native_unit, guest_unit, signature=None):
    """Compare C declarations using pointer roles observed in the wrapper.

    A role describes representation and never proves bounds or lifetime.
    """
    findings, checked = [], []
    native_records = {r["id"]: r for r in native_unit.get("records", [])}
    guest_records = {r["id"]: r for r in guest_unit.get("records", [])}
    native = registration.get("function")
    native_params = native.get("params", [])[1:] if native else []
    guest_params = guest_function.get("params", []) if guest_function else []
    codes = (signature or registration_signature(registration)).codes
    evidence = (native or {}).get("memory_evidence", [])
    observations = {}
    offsets_by_record = {}
    reinterpreted = set()
    for item in evidence:
        if "offset_param" in item:
            uses = offsets_by_record.setdefault((item["offset_param"], item["record"]), {})
            uses.setdefault(item["offset_field"], set()).add(item.get("offset_use"))
        elif item.get("kind") == "typed_reinterpretation":
            reinterpreted.add(item["param"])
        elif item.get("kind") == "member_copy":
            source = native_records.get(item["source_type"].get("record"))
            target = native_records.get(item["native_type"].get("record"))
            path = f"param[{item['param']}].copy"
            if source is None or target is None:
                findings.append(
                    finding(
                        "unverified",
                        "MEMORY_EVIDENCE",
                        "Copied member records are unavailable",
                        path,
                    )
                )
            else:
                findings.extend(
                    compare_record(
                        source,
                        target,
                        path,
                        guest_records=native_records,
                        native_records=native_records,
                        guest_unit=native_unit,
                        native_unit=native_unit,
                        by_value_copy=True,
                    )
                )
        elif "param" in item:
            observations.setdefault(item["param"], []).append(item)

    def add(status, code, path, message, **extra):
        findings.append(finding(status, code, message, path=path, **extra))

    def compare_scalars(guest_type, native_type, path, by_value_copy=False):
        findings.extend(
            compare_record(
                _scalar_record(guest_type, guest_unit.get("endian")),
                _scalar_record(native_type, native_unit.get("endian")),
                path,
                by_value_copy=by_value_copy,
            )
        )

    def leading_member(guest_record, size, kinds, path, visited=None):
        visited = set() if visited is None else visited
        if guest_record and id(guest_record) in visited:
            add("unverified", "MEMORY_EVIDENCE", path, "Recursive guest prefix is unavailable")
            return None
        if guest_record:
            visited.add(id(guest_record))
        # A matching byte count is useful only when it identifies a unique
        # member at offset zero. Never choose an active union alternative.
        if not guest_record or guest_record.get("probe_error") or not isinstance(size, int):
            add("unverified", "MEMORY_EVIDENCE", path, "Guest prefix measurement unavailable")
            return None
        leading = [
            field["type"]
            for field in guest_record.get("fields", [])
            if not guest_record.get("union")
            and field.get("offset") == 0
            and not field.get("bitfield")
            and not field.get("anonymous_union_group")
            and field["type"].get("kind") in kinds
            and field["type"].get("size") == size
        ]
        if not leading and not guest_record.get("union"):
            nested = [
                field["type"]
                for field in guest_record.get("fields", [])
                if field.get("offset") == 0
                and not field.get("bitfield")
                and not field.get("anonymous_union_group")
                and field["type"].get("kind") == "record"
            ]
            if len(nested) == 1:
                child = guest_records.get(nested[0].get("record"))
                if child:
                    return leading_member(child, size, kinds, path, visited)
        if len(leading) != 1:
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                f"Copied prefix of {size} bytes cannot be paired with "
                f"guest record of {guest_record.get('size')} bytes",
            )
            return None
        return leading[0]

    def compare_records(gp, np, path, index, mapping, inferred, by_value_copy=False):
        guest_record = guest_records.get(gp.get("record"))
        native_record = native_records.get(np.get("record"))
        if guest_record is None or native_record is None:
            message = (
                "Inferred record definition unavailable"
                if inferred
                else "Record declaration unavailable or ambiguous"
            )
            add("unverified", "MEMORY_EVIDENCE", path, message)
            return
        if by_value_copy and any(
            r.get("probe_error") or not isinstance(r.get("size"), int)
            for r in (guest_record, native_record)
        ):
            add("unverified", "MEMORY_EVIDENCE", path, "Copied record measurements are incomplete")
            return
        if by_value_copy and guest_record.get("size", 0) > native_record.get("size", 0):
            gp = leading_member(guest_record, native_record["size"], {"record"}, path)
            if not gp:
                return
            guest_record = guest_records.get(gp.get("record"))
            if guest_record is None:
                add("unverified", "MEMORY_EVIDENCE", path, "Guest prefix record is unavailable")
                return
        if inferred and (
            guest_record.get("name") != native_record.get("name")
            or separate_definitions(guest_record, native_record, guest_unit, native_unit)
        ):
            add(
                "warning",
                "PRIVATE_RECORD_COPY",
                path,
                "Erased native pointer uses a separate record definition",
                native_location=native_record.get("location"),
                guest_location=guest_record.get("location"),
            )
        if mapping.get("kind") == "record_array" and not _matches_element(
            mapping, np, native_record
        ):
            add(
                "unverified",
                "MEMORY_EVIDENCE",
                path,
                "Validation element type differs from the wrapper pointee",
            )
            return
        uses = offsets_by_record.get((index, native_record["id"]), {})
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
                guest_unit=guest_unit,
                native_unit=native_unit,
                guest_records=guest_records,
                offset_fields=offsets,
                incomplete_offsets=incomplete,
                checked=checked,
                by_value_copy=by_value_copy,
            )
        )

    result = (guest_function or {}).get("result", {})
    if result.get("kind") == "pointer":
        native_result = (native or {}).get("result", {})
        byte_result = _byte_pointer(result, allow_void=True)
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
        nk, gk = nt.get("kind"), gt.get("kind")
        if nk != "pointer" and gk != "pointer" and code not in ("*", "$"):
            continue
        issue = _pointer_issue(nt, gt, code, guest_function, path)
        if issue:
            findings.append(issue)
            continue
        if gt.get("variadic_buffer"):
            continue
        observed = _merge_accesses(observations.get(index, []), native_records)
        byte_pair = all(_byte_pointer(t, True) for t in (nt, gt))
        observed = [
            e
            for e in observed
            if not (
                byte_pair
                and e.get("copy")
                and e.get("native_type", {}).get("kind") in SCALAR_KINDS
                and not e.get("copy_invalid_extent")
            )
        ]
        for item in observed:
            if (
                item.get("copy")
                and item.get("native_type", {}).get("kind") == "record"
                and index + 1 < len(codes)
                and codes[index + 1] == "~"
                and item.get("copy_length_param") == index + 1
            ):
                gp = gt.get("pointee", {})
                native_type = item["native_type"]
                guest_size = guest_records.get(gp.get("record"), {}).get("size", gp.get("size"))
                native_size = native_records.get(native_type.get("record"), {}).get("size")
                item["copy_complete"] = bool(
                    item.get("copy_length_checked")
                    or isinstance(guest_size, int)
                    and guest_size == native_size
                )
        if any(
            e.get("copy_invalid_extent") or (e.get("copy") and not e.get("copy_complete"))
            for e in observed
        ):
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "Copy extent does not establish the complete observed object",
            )
            continue
        if any(e.get("kind") == "unresolved_cast" for e in observed):
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "Native typed access has conflicting or incomplete evidence"
                + (
                    " in helper " + next(e["helper"] for e in observed if e.get("helper"))
                    if any(e.get("helper") for e in observed)
                    else ""
                )
                + (
                    " at "
                    + next(e["access_location"] for e in observed if e.get("access_location"))
                    if any(e.get("access_location") for e in observed)
                    else ""
                ),
            )
            # A unique record remains measurable even when its use is incomplete.
            candidates = [
                e.get("native_type", {})
                for e in observed
                if e.get("kind") in ("record_cast", "unresolved_cast")
            ]
            if len(candidates) == 1 and candidates[0].get("kind") == "record":
                before = len(findings)
                compare_records(
                    gt.get("pointee", {}),
                    candidates[0],
                    path,
                    index,
                    {},
                    True,
                    by_value_copy=all(
                        e.get("copy")
                        for e in observed
                        if e.get("kind") in ("record_cast", "unresolved_cast")
                    ),
                )
                findings[before:] = [f for f in findings[before:] if f["status"] == "mismatch"]
            continue
        if index in reinterpreted:
            # Continue the declared comparison so confirmed mismatches survive.
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "The wrapper or its helper reinterprets a typed native pointer",
            )
        roles = [e for e in observed if not (byte_pair and e.get("copy"))]
        mapping = _role(nt, gt, codes, index, roles)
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
        casts = [e for e in observed if e.get("kind") == "record_cast"]
        if kind == "opaque_handle" or (code == "$" and not casts):
            continue
        if (
            casts
            and byte_pair
            and any(
                e.get("copy") or e.get("native_type", {}).get("kind") == "record" for e in casts
            )
        ):
            for cast in casts:
                typ = cast.get("native_type", {})
                if typ.get("kind") != "record":
                    continue
                rec = native_records.get(typ.get("record"), {})
                if (
                    not cast.get("copy")
                    and not rec.get("probe_error")
                    and (rec.get("align") or 0) > 1
                ):
                    add(
                        "mismatch",
                        "LAYOUT_ALIGNMENT",
                        path + ".align",
                        "Native in-place record access exceeds byte alignment",
                    )
                else:
                    add(
                        "unverified",
                        "MEMORY_ROLE",
                        path,
                        "Guest declares bytes while native code observes "
                        + (rec.get("name") or "a record"),
                    )
            continue
        if kind == "buffer" and not casts:
            continue

        # Choose the effective pointee once. Declared, translated and inferred
        # pointers share comparisons but have different evidence requirements.
        gp = gt.get("pointee", {})
        np = nt.get("pointee", {})
        inferred = False
        if kind == "offset":
            np = mapping.get("native_type", {})
        elif nk != "pointer" or gk != "pointer":
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "Integer pointer facade has no observed typed address conversion",
            )
            continue
        elif (
            _byte_pointer(nt, True)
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
            np = casts[0]["native_type"]
            inferred = True

        copied = inferred and bool(casts[0].get("copy"))
        if copied and gp.get("kind") == "record" and np.get("kind") in SCALAR_KINDS:
            packet = guest_records.get(gp.get("record"))
            gp = leading_member(packet, np.get("size"), SCALAR_KINDS, path)
            if not gp:
                continue
        kinds = {gp.get("kind"), np.get("kind")}
        if kinds <= SCALAR_KINDS:
            compare_scalars(gp, np, path, copied)
        elif kinds == {"record"}:
            for cast in casts:
                copied_type = cast.get("native_type", {})
                if (
                    not inferred
                    and cast.get("copy")
                    and copied_type.get("kind") == "record"
                    and copied_type.get("record") != np.get("record")
                ):
                    compare_records(
                        gp, copied_type, path, index, mapping, False, by_value_copy=True
                    )
            compare_records(
                gp,
                np,
                path,
                index,
                mapping,
                inferred,
                by_value_copy=copied,
            )
        elif kind == "offset":
            add("unverified", "MEMORY_EVIDENCE", path, "Typed offset pointee unavailable")
        elif inferred and kinds & SCALAR_KINDS:
            add(
                "mismatch",
                "MEMORY_ROLE",
                path,
                "Guest and inferred native pointee categories disagree",
            )
        elif inferred:
            add("unverified", "MEMORY_EVIDENCE", path, "Inferred record definition unavailable")
        elif not kind and "void" in kinds:
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "Erased pointee has no usable C type or observed memory role",
            )
        elif "record" in kinds:
            add("mismatch", "MEMORY_ROLE", path, "Guest and native pointee categories disagree")
        else:
            add("unverified", "MEMORY_ROLE", path, "Unsupported C pointee type")
    return findings, checked
