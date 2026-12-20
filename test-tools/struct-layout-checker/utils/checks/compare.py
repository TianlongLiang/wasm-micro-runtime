"""Compare typed guest and native memory representations."""

from copy import deepcopy
from itertools import groupby
from os.path import commonprefix

from ..compiler.layouts import PADDING_NAME, union_groups
from ..compiler.path_mapping import source_position
from ..reporting.findings import finding


def _child(path, name):
    return f"{path}.{name}" if path else name


def _memberships(fields, aliases=None):
    """Use member names to identify anonymous unions across translation units."""
    aliases = aliases or {}

    def names(fields):
        return sorted(aliases.get(f["name"], f["name"]) for f in fields)

    paths = {}
    for group in union_groups(fields).values():
        members = names(f for arm in group.values() for f in arm)
        for arm in group.values():
            alternative = names(arm)
            for field in arm:
                paths.setdefault(field["name"], []).append(
                    {"union": members, "alternative": alternative}
                )
    return paths


def _promoted_offset_aliases(guest, native, path, offsets):
    """Pair a single renamed offset only when all other names agree."""
    if not offsets:
        return {}
    gnames = {f["name"]: f for f in guest}
    nnames = {f["name"]: f for f in native}
    removed, added = gnames.keys() - nnames.keys(), nnames.keys() - gnames.keys()
    if len(removed) == len(added) == 1:
        pointer, offset = removed.pop(), added.pop()
        key = _child(path, offset)
        if (
            key in offsets
            and gnames[pointer]["type"]["kind"] == "pointer"
            and gnames[pointer].get("anonymous_union_group")
            and nnames[offset].get("anonymous_union_group")
        ):
            return {offset: pointer}
    return {}


def type_shape(value, unit):
    """Normalize a declaration while retaining the layout of each nested type."""
    records = {r["id"]: r for r in unit["records"]}

    def semantic(value, active=()):
        if isinstance(value, list):
            return [semantic(v, active) for v in value]
        if not isinstance(value, dict):
            return value
        result = {
            k: deepcopy(v) if k == "values" else semantic(v, active)
            for k, v in value.items()
            if k
            not in (
                "name",
                "spelling",
                "canonical",
                "location",
                "id",
                "record",
                "source",
                "referenced",
                "anonymous_union_group",
                "anonymous_union_path",
            )
        }
        key = value.get("record")
        if key:
            if key not in records:
                result["record"] = key
            elif key in active:
                result["recursive_record"] = active.index(key)
            else:
                rec = records[key]
                result["record"] = {
                    k: semantic(v, (*active, key))
                    for k, v in rec.items()
                    if k not in ("id", "name", "spelling", "location", "fields")
                }
                # Field names remain part of the shared C contract.
                fields = rec.get("fields") or []
                memberships = _memberships(fields)
                ordered = (
                    sorted(fields, key=lambda f: f["name"])
                    if rec.get("union")
                    else _member_order(fields)
                )
                result["record"]["fields"] = [
                    dict(
                        semantic(f, (*active, key)),
                        name=f["name"],
                        membership=memberships.get(f["name"]),
                    )
                    for f in ordered
                ]
        return result

    return semantic(value)


def _private_enum_extension(guest, native):
    """Allow a sentinel to shorten the common prefix of a private enum."""

    def variants(values):
        prefix = commonprefix(list(values))
        lengths = [0, *(i + 1 for i, ch in enumerate(prefix) if ch == "_")]
        return [{key[length:]: value for key, value in values.items()} for length in lengths]

    return any(
        (g.keys() < n.keys() or n.keys() < g.keys())
        and g.keys() & n.keys()
        and all(g[key] == n[key] for key in g.keys() & n.keys())
        for g in variants(guest)
        for n in variants(native)
    )


def _enum_difference(guest, native, path, code, *, private=False, **locations):
    """Pair enumerators by exact names or suffixes after a shared prefix."""
    gv, nv = guest.get("values"), native.get("values")
    state, reason = "mismatch", None
    if any(not isinstance(v, dict) or not v or None in v.values() for v in (gv, nv)):
        state = "unverified"
        if code == "LAYOUT_ENUM":
            code = "LAYOUT_EVIDENCE"
        reason = "Enum constants are unavailable"
    elif gv.keys() != nv.keys():

        def suffixes(values):
            prefix = commonprefix(list(values))
            prefix = prefix[: prefix.rfind("_") + 1]
            return {name[len(prefix) :]: value for name, value in values.items()}

        gs, ns = suffixes(gv), suffixes(nv)
        if gs.keys() == ns.keys():
            gv, nv = gs, ns
        elif private and _private_enum_extension(gv, nv):
            state, code = "unverified", "LAYOUT_PRIVATE_ENUM"
            reason = "Private enum has additional enumerators with no shared partner"
        elif all(gs[key] == ns[key] for key in gs.keys() & ns.keys()) and sorted(
            map(str, gv.values())
        ) == sorted(map(str, nv.values())):
            state = "unverified"
            reason = "Enum names cannot be paired after removing their prefixes"
    if not reason and gv == nv:
        return None
    return finding(
        state,
        code,
        reason or f"guest={gv!r} native={nv!r}",
        path,
        expected=gv,
        actual=nv,
        **locations,
    )


def compare_scalar_enums(guest, native):
    """Compare the C contract only at positions declared as enums on both sides."""
    paths, findings = [], []
    pairs = [
        (f"param[{i}]", g, n) for i, (g, n) in enumerate(zip(guest["params"], native["params"][1:]))
    ]
    pairs.append(("result", guest["result"], native["result"]))
    for path, g, n in pairs:
        if g["kind"] == n["kind"] == "enum":
            paths.append(path)
            difference = _enum_difference(g, n, path, "SCALAR_ENUM")
            if difference:
                findings.append(difference)
    return paths, findings


def _member_order(fields, aliases=None):
    """Keep struct order while allowing reordered members within a promoted union."""
    aliases = aliases or {}
    for group, members in groupby(fields, key=lambda f: f.get("anonymous_union_group")):
        yield from (
            sorted(members, key=lambda f: aliases.get(f["name"], f["name"])) if group else members
        )


def _implicit_gaps(record):
    """Find whole byte gaps between non-overlapping fields and at the tail."""
    size = record.get("size")
    if (
        not isinstance(size, int)
        or record.get("union")
        or record.get("anonymous_union")
        or record.get("guest_schema")
    ):
        return None
    gaps = set()
    end = 0
    for field in record["fields"]:
        start, width = field.get("offset"), field["type"].get("size")
        if (
            "bit_width" in field
            or field.get("anonymous_union_group")
            or not isinstance(start, int)
            or not isinstance(width, int)
            or start < end
            or width <= 0
            or start + width > size
        ):
            return None
        if end and start > end:
            gaps.add((end, start))
        end = start + width
    if end and end < size:
        gaps.add((end, size))
    return gaps


def _data_fields(guest, native, *, implementation, report_gap):
    """Pair an unmatched padding declaration only with an actual hole."""
    gf, nf = guest["fields"], native["fields"]
    unmatched = {f["name"] for f in gf} ^ {f["name"] for f in nf}
    if not unmatched or guest.get("size") != native.get("size"):
        return gf, nf
    guest_gaps, native_gaps = _implicit_gaps(guest), _implicit_gaps(native)
    if guest_gaps is None or native_gaps is None:
        return gf, nf

    def in_gap(field, gaps, side):
        if field["name"] not in unmatched:
            return False
        typ, start = field["type"], field["offset"]
        if (start, start + typ["size"]) not in gaps:
            return False
        if typ["kind"] == "array":
            if typ.get("count") != typ["size"]:
                return False
            typ = typ.get("element", {})
        if typ.get("kind") != "int" or typ.get("size") != 1:
            return False
        if implementation:
            return PADDING_NAME.fullmatch(field["name"]) and field.get("referenced") is False
        # Matching the physical gap lets us pair subsequent members. The
        # declarations alone cannot establish the purpose of the extra bytes.
        report_gap(field, side)
        return True

    return (
        [f for f in gf if not in_gap(f, native_gaps, "guest")],
        [f for f in nf if not in_gap(f, guest_gaps, "native")],
    )


def _enum_fits_integer(enum_type, integer_type):
    """An enum and integer can share storage when all values fit both."""
    size = enum_type.get("size")
    values = enum_type.get("values")
    if (
        not isinstance(size, int)
        or size <= 0
        or size != integer_type.get("size")
        or not isinstance(values, dict)
        or not values
        or any(t.get("signed") is None for t in (enum_type, integer_type))
    ):
        return None
    try:
        numbers = [int(value) for value in values.values()]
    except (ValueError, TypeError):
        return None
    for typ in (enum_type, integer_type):
        width = size * 8
        minimum = -(1 << (width - 1)) if typ["signed"] else 0
        maximum = (1 << (width - int(typ["signed"]))) - 1
        if any(value < minimum or value > maximum for value in numbers):
            return False
    return True


def separate_definitions(guest, native, guest_unit=None, native_unit=None):
    """Compare source positions in the respective compilation directories."""
    return bool(
        guest.get("location")
        and native.get("location")
        and source_position(guest_unit or {}, guest["location"])
        != source_position(native_unit or {}, native["location"])
    )


def compare_record(
    guest,
    native,
    path="",
    *,
    guest_records=None,
    native_records=None,
    guest_unit=None,
    native_unit=None,
    offset_fields=(),
    incomplete_offsets=(),
    checked=None,
    by_value_copy=False,
    implementation=False,
):
    """Compare nested fields and count a complete comparison even if it differs."""
    findings = []
    current_locations = {}
    union_layout = False
    union_schema = False
    char_reported = set()
    private = False
    offset_paths = {_child(path, field) for field in offset_fields}
    uncertain_paths = {_child(path, field) for field in incomplete_offsets}

    def issue(status, code, path, expected=None, actual=None, message=None, **details):
        findings.append(
            finding(
                status,
                code,
                message or f"guest={expected!r} native={actual!r}",
                path=path,
                expected=expected,
                actual=actual,
                **current_locations,
                **details,
            )
        )

    def equal(code, path, g, n):
        if g is None or n is None:
            issue("unverified", "LAYOUT_EVIDENCE", path, g, n)
        elif g != n:
            issue("mismatch", code, path, g, n)

    def enum(g, n, path):
        difference = _enum_difference(
            g, n, path, "LAYOUT_ENUM", private=private, **current_locations
        )
        if difference:
            findings.append(difference)

    def compare_type(g, n, path, offset=False, same_offset=True):
        gk, nk = g.get("kind"), n.get("kind")
        variable_extent = any(
            t.get("kind") == "array" and (not isinstance(t.get("count"), int) or t["count"] <= 0)
            for t in (g, n)
        )
        if variable_extent:
            issue(
                "unverified",
                "LAYOUT_UNSUPPORTED",
                path,
                message="Cannot establish a flexible or empty array extent",
            )
        else:
            equal("LAYOUT", path, g.get("size"), n.get("size"))
        supported = {"int", "enum", "bool", "float", "array", "record", "pointer"}
        if gk not in supported or nk not in supported:
            issue("unverified", "LAYOUT_UNSUPPORTED", path, gk, nk)
            return
        if offset:
            if (
                gk != "pointer"
                or nk != "int"
                or g.get("size") != 4
                or n.get("size") != 4
                or n.get("signed") is not False
            ):
                issue(
                    "mismatch",
                    "LAYOUT_REPRESENTATION",
                    path,
                    "wasm32 pointer -> unsigned 32-bit offset",
                    (g, n),
                )
            return
        if gk != nk:
            if (
                by_value_copy
                and {gk, nk} == {"float", "int"}
                and isinstance(g.get("size"), int)
                and g["size"] > 0
                and g["size"] == n.get("size")
                and isinstance(g.get("align"), int)
                and g["align"] == n.get("align")
            ):
                issue(
                    "unverified",
                    "LAYOUT_COPY_REPRESENTATION",
                    path,
                    message="Equal-width floating and integer storage may carry raw bits or numeric values",
                )
                return
            if (
                gk == "pointer"
                and nk == "int"
                and g.get("size") == 4
                and n.get("size") == 4
                and n.get("signed") is False
                and same_offset
            ):
                issue(
                    "unverified",
                    "LAYOUT_POINTER",
                    path,
                    message=(
                        "Embedded guest address has no observed application-offset conversion"
                        if implementation
                        else "The declarations cannot establish translation of this embedded guest address"
                    ),
                )
                return
            if (
                private
                and {gk, nk} == {"int", "enum"}
                and g.get("size") == n.get("size")
            ):
                enum_type, integer_type = (g, n) if gk == "enum" else (n, g)
                fits = _enum_fits_integer(enum_type, integer_type)
                if fits is not False:
                    issue(
                        "unverified",
                        "LAYOUT_PRIVATE_TYPE" if fits else "LAYOUT_EVIDENCE",
                        path,
                        gk,
                        nk,
                        (
                            "Private enum values fit the integer storage"
                            if fits
                            else "Enum values or integer representation are unavailable"
                        ),
                    )
                    return
            issue("mismatch", "LAYOUT_TYPE", path, gk, nk)
            return
        if gk in ("int", "enum"):
            plain_char = all(
                t.get("canonical", t.get("spelling", ""))
                .replace("const", "")
                .replace("volatile", "")
                .strip()
                == "char"
                for t in (g, n)
            )
            if (
                plain_char
                and g.get("signed") is not None
                and n.get("signed") is not None
                and g["signed"] != n["signed"]
            ):
                key = tuple(current_locations.values())
                if key not in char_reported:
                    issue(
                        "mismatch",
                        "CHAR_SIGNEDNESS",
                        path,
                        g["signed"],
                        n["signed"],
                        "Plain char has different signedness. Build the guest with "
                        "-funsigned-char to match an unsigned-char native target, or "
                        "use unsigned char or uint8_t in shared records",
                    )
                    char_reported.add(key)
            else:
                equal("LAYOUT_SIGNEDNESS", path, g.get("signed"), n.get("signed"))
            if gk == "enum":
                enum(g, n, path)
        elif gk == "bool":
            if g.get("size") != 1 or n.get("size") != 1:
                issue(
                    "unverified",
                    "LAYOUT_UNSUPPORTED",
                    path,
                    message="Boolean representation outside supported byte bool",
                )
        elif gk == "float":
            # These Clang targets use IEEE f32 and f64.
            if g.get("size") not in (4, 8) or n.get("size") not in (4, 8):
                issue(
                    "unverified",
                    "LAYOUT_UNSUPPORTED",
                    path,
                    message="Floating point format outside supported f32/f64",
                )
        elif gk == "array":
            if not variable_extent:
                equal("LAYOUT_EXTENT", path, g.get("count"), n.get("count"))
            compare_type(
                g.get("element", {}), n.get("element", {}), path + "[]", same_offset=same_offset
            )
        elif gk == "record":
            gr = (guest_records or {}).get(g.get("record"))
            nr = (native_records or {}).get(n.get("record"))
            if gr is None or nr is None:
                issue(
                    "unverified",
                    "LAYOUT_EVIDENCE",
                    path,
                    message="Nested record declaration unavailable",
                )
            else:
                compare_nested(gr, nr, path)
        elif gk == "pointer":
            issue(
                "unverified",
                "LAYOUT_POINTER",
                path,
                message=(
                    "Embedded address has no observed application-offset conversion"
                    if implementation
                    else "Embedded pointer storage cannot establish address translation"
                ),
            )

    def union_pairs(gfields, nfields, path):
        """Pair by name, reporting missing alternatives before field differences."""
        if any(not f["name"] for f in [*gfields, *nfields]):
            issue("unverified", "LAYOUT_EVIDENCE", path, message="Union member names are required")
        by_name = {f["name"]: f for f in nfields}
        if len(by_name) != len(nfields) or len({f["name"] for f in gfields}) != len(gfields):
            issue("unverified", "LAYOUT_EVIDENCE", path, message="Duplicate union member names")
        pairs = []
        for gf in gfields:
            name = gf["name"]
            if name in by_name:
                pairs.append((gf, by_name.pop(name)))
            else:
                issue(
                    "mismatch",
                    "LAYOUT_FIELD",
                    _child(path, name),
                    "present",
                    "missing",
                )
        for name in by_name:
            issue(
                "mismatch",
                "LAYOUT_FIELD",
                _child(path, name),
                "missing",
                "present",
            )
        return pairs

    def compare_bitfield(g, n, path):
        keys = ("bit_width", "bit_mask", "bit_one")
        if any(key not in f for f in (g, n) for key in keys):
            issue(
                "unverified",
                "LAYOUT_UNSUPPORTED",
                path,
                message="Bitfield representation requires compiler object measurements",
            )
            return
        gt, nt = g["type"], n["type"]
        equal("LAYOUT_TYPE", path, gt.get("kind"), nt.get("kind"))
        for key in keys:
            equal("LAYOUT_BITFIELD", _child(path, key), g[key], n[key])
        equal("LAYOUT_SIGNEDNESS", path, gt.get("signed"), nt.get("signed"))
        if gt.get("kind") == nt.get("kind") == "enum":
            enum(gt, nt, path)

    def compare_nested(g, n, path):
        nonlocal current_locations, private
        previous, previous_private = current_locations, private
        private = separate_definitions(g, n, guest_unit, native_unit)
        current_locations = dict(
            guest_location=g.get("location"), native_location=n.get("location")
        )
        compare_members(g, n, path)
        current_locations, private = previous, previous_private

    def compare_members(g, n, path):
        nonlocal union_layout, union_schema
        if g.get("probe_error") or n.get("probe_error"):
            issue(
                "unverified",
                "LAYOUT_EVIDENCE",
                path,
                message="; ".join(str(r["probe_error"]) for r in (g, n) if r.get("probe_error")),
            )
            return
        is_union = bool(g.get("union") or n.get("union"))
        if any(r.get("anonymous_union") and not r.get("anonymous_union_measured") for r in (g, n)):
            issue(
                "unverified",
                "LAYOUT_UNSUPPORTED",
                path,
                message="Promoted anonymous union members need independent union layout evidence",
            )
        elif bool(g.get("union")) != bool(n.get("union")):
            issue(
                "mismatch",
                "LAYOUT_TYPE",
                path,
                "union" if g.get("union") else "struct",
                "union" if n.get("union") else "struct",
            )
        elif is_union or g.get("anonymous_union") or n.get("anonymous_union"):
            union_layout = True
            union_schema |= bool(g.get("guest_schema") or n.get("guest_schema"))
        for key, code in (
            ("size", "LAYOUT"),
            ("endian", "LAYOUT_ENDIAN"),
        ):
            equal(code, _child(path, key), g.get(key), n.get(key))
        # Only the address of the root object has an alignment requirement.
        # Nested padding and field placement are covered by sizes and offsets.
        if g is guest and n is native and not by_value_copy:
            ga, na = g.get("align"), n.get("align")
            if ga is None or na is None:
                issue("unverified", "LAYOUT_EVIDENCE", _child(path, "align"), ga, na)
            elif na > ga:
                issue("mismatch", "LAYOUT_ALIGNMENT", _child(path, "align"), ga, na)
        gfields = g.get("fields")
        nfields = n.get("fields")
        if gfields is None or nfields is None:
            issue("unverified", "LAYOUT_EVIDENCE", path, gfields, nfields)
            return

        def report_gap(field, side):
            start = field["offset"]
            end = start + field["type"]["size"]
            issue(
                "unverified",
                "LAYOUT_PADDING",
                _child(path, field["name"]),
                message=f"Only the {side} declares a member in the other struct's padding "
                f"at bytes [{start}, {end})",
            )

        gfields, nfields = _data_fields(g, n, implementation=implementation, report_gap=report_gap)
        if len(gfields) != len(nfields):
            issue("mismatch", "LAYOUT_FIELD", path, len(gfields), len(nfields))
        aliases = {}
        if is_union:
            pairs = union_pairs(gfields, nfields, path)
        else:
            aliases = _promoted_offset_aliases(gfields, nfields, path, offset_paths)
            pairs = zip(_member_order(gfields), _member_order(nfields, aliases))
        guest_names = {field["name"] for field in gfields}
        native_names = {field["name"] for field in nfields}
        guest_membership = _memberships(gfields)
        native_membership = _memberships(nfields, aliases)
        for gf, nf in pairs:
            name = gf["name"]
            child_path = _child(path, name)
            gp, np = guest_membership.get(name), native_membership.get(nf["name"])
            if gp != np:
                issue(
                    "mismatch",
                    "LAYOUT_TYPE",
                    child_path,
                    gp,
                    np,
                    "Promoted union membership differs",
                    guest_field_location=gf.get("location"),
                    native_field_location=None if n.get("guest_schema") else nf.get("location"),
                )
            if not name or not nf["name"]:
                issue("unverified", "LAYOUT_EVIDENCE", child_path, message="Anonymous field")
            native_path = _child(path, nf["name"])
            offset = native_path in offset_paths and gf["type"]["kind"] == "pointer"
            if not offset:
                if (
                    private
                    and name != nf["name"]
                    and name
                    and nf["name"]
                    and nf["name"] not in guest_names
                    and name not in native_names
                    and g.get("size") == n.get("size")
                    and gf.get("offset") == nf.get("offset")
                    and gf["type"].get("size") == nf["type"].get("size")
                ):
                    issue(
                        "unverified",
                        "LAYOUT_PRIVATE_FIELD",
                        child_path,
                        name,
                        nf["name"],
                        "Private record field names differ",
                    )
                else:
                    equal("LAYOUT_FIELD", child_path, name, nf["name"])
            elif native_path in uncertain_paths:
                issue(
                    "unverified",
                    "LAYOUT_POINTER",
                    child_path,
                    message="No consistent full-width translation of the original embedded offset",
                )
            if "bit_width" in gf or "bit_width" in nf:
                compare_bitfield(gf, nf, child_path)
                continue
            equal("LAYOUT", child_path, gf.get("offset"), nf.get("offset"))
            compare_type(
                gf["type"],
                nf["type"],
                child_path,
                offset,
                same_offset=(gf.get("offset") is not None and gf.get("offset") == nf.get("offset")),
            )

    compare_nested(guest, native, path)
    if checked is not None and not any(f["status"] == "unverified" for f in findings):
        checked.append(
            {
                "path": path,
                "guest": guest.get("name"),
                "native": native.get("name"),
                "guest_size": guest.get("size"),
                "native_size": native.get("size"),
            }
        )
        if union_layout:
            checked[-1]["union_layout_only"] = True
            checked[-1]["union_member_coverage"] = (
                "guest-declarations" if union_schema else "both-declarations"
            )
    return findings
