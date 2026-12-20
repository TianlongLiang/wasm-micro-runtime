"""Check declared pointer contracts using only C types and WAMR signatures."""

from ..reporting.findings import finding
from .compare import compare_record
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


def check_declared_memory(registration, guest_function, native_unit, guest_unit, signature=None):
    """Compare the interface even if a wrapper ignores or reinterprets its argument."""
    findings, checked = [], []
    native = registration["function"]["params"][1:]
    guest = guest_function["params"]
    codes = (signature or registration_signature(registration)).codes
    native_records = {r["id"]: r for r in native_unit.get("records", [])}
    guest_records = {r["id"]: r for r in guest_unit.get("records", [])}

    def add(status, code, path, message, **details):
        findings.append(finding(status, code, message, path=path, **details))

    if guest_function.get("result", {}).get("kind") == "pointer":
        add(
            "unverified",
            "MEMORY_ROLE",
            "result",
            "The declaration cannot establish how the wrapper returns a guest address",
        )

    for index in range(max(len(native), len(guest), len(codes))):
        nt = native[index] if index < len(native) else {}
        gt = guest[index] if index < len(guest) else {}
        code = codes[index] if index < len(codes) else None
        if nt.get("kind") != "pointer" and gt.get("kind") != "pointer" and code not in ("*", "$"):
            continue
        path = f"param[{index}]"
        issue = _pointer_issue(nt, gt, code, guest_function, path)
        if issue:
            findings.append(issue)
            continue
        if gt.get("variadic_buffer") or code == "$":
            continue
        if code != "*":
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "No declared conversion between the guest address and native parameter",
            )
            continue
        if codes[index + 1 : index + 2] == ["~"]:
            _check_length(
                {"length_param": index + 1, "units": "bytes"}, index, codes, native, guest, add
            )
            if _byte_pointer(nt, True) and _byte_pointer(gt, True):
                continue

        gp, np = gt.get("pointee", {}), nt.get("pointee", {})
        kinds = {gp.get("kind"), np.get("kind")}
        if kinds <= SCALAR_KINDS:
            findings.extend(
                compare_record(
                    _scalar_record(gp, guest_unit.get("endian")),
                    _scalar_record(np, native_unit.get("endian")),
                    path,
                )
            )
        elif kinds == {"record"}:
            gr = guest_records.get(gp.get("record"))
            nr = native_records.get(np.get("record"))
            if gr is None or nr is None:
                add(
                    "unverified",
                    "MEMORY_EVIDENCE",
                    path,
                    "Record declaration unavailable or ambiguous",
                )
                continue
            findings.extend(
                compare_record(
                    gr,
                    nr,
                    path,
                    guest_records=guest_records,
                    native_records=native_records,
                    guest_unit=guest_unit,
                    native_unit=native_unit,
                    checked=checked,
                )
            )
        elif "void" in kinds or any(_byte_pointer(t, True) for t in (nt, gt)):
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "The declarations do not establish a common pointee or byte-buffer contract",
            )
        elif "record" in kinds and kinds & SCALAR_KINDS:
            add("mismatch", "MEMORY_ROLE", path, "Guest and native pointee categories disagree")
        else:
            add(
                "unverified",
                "MEMORY_ROLE",
                path,
                "The interface cannot establish the representation of this pointee",
            )
    return findings, checked
