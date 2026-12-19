"""Measure reachable C record layouts with the compiler that built each source."""

import re
from copy import deepcopy

from .probe import measure, measure_objects

# C11 generic selection also classifies enums by their compatible integer type.
# Taking the address makes GCC reject fields with reversed scalar storage
# order, where object byte order would be misleading. _Generic never evaluates it.
_SCALAR = """_Generic(*(&({expr})), char: ((char)-1 < 0 ? 1 : 2),
    signed char: 1, short: 1, int: 1, long: 1, long long: 1,
    unsigned char: 2, unsigned short: 2, unsigned int: 2,
    unsigned long: 2, unsigned long long: 2,
    float: 3, double: 3, long double: 3, _Bool: 4, {wide} default: 0)"""
_WIDE = "__int128: 1, unsigned __int128: 2,"


def roots(function, native=False):
    """Return records passed by pointer or recovered from app offsets."""
    params = function["params"][1:] if native else function["params"]
    types = [p.get("pointee", {}) for p in params]
    if native:
        types.extend(
            e["native_type"]
            for e in function.get("memory_evidence", [])
            if e.get("kind") in ("offset", "record_cast")
        )
    return {t["record"] for t in types if t.get("kind") == "record"}


def union_groups(fields):
    """Group promoted fields by the direct alternative at each level."""
    groups = {}
    for field in fields:
        group = field.get("anonymous_union_group")
        if group:
            # Older facts described only flat alternatives.
            path = field.get("anonymous_union_path", [(group, field["name"])])
            for union, alternative in path:
                groups.setdefault(union, {}).setdefault(alternative, []).append(field)
    return groups


def measure_records(unit, ids, command):
    """Compile one batch per source. Return only the measured records.

    Discovery supplies type names, field paths and enumerator names. The
    compiler supplies offsets, widths, alignments, signedness and values.
    """
    records = {r["id"]: r for r in unit["records"]}
    measured, expressions, scalars, enums, shapes = {}, [], [], [], []
    bitfields = []

    def read(dest, key, expr):
        expressions.append((dest, key, expr))

    def require(value, condition):
        outcome = {}
        read(outcome, "valid", condition)
        shapes.append((value, outcome))

    def enum_values(typ):
        for name in typ["values"]:
            parts = {}
            read(parts, "negative", f"({name}) < 0")
            read(parts, "low", f"(unsigned long long)({name})")
            if typ.get("size", 0) > 8:
                read(parts, "high", f"((unsigned __int128)({name})) >> 64")
            enums.append((typ["values"], name, parts))

    def field_type(typ, value):
        kind = typ["kind"]
        # A flexible member has no sizeof, but the record, the member's
        # offset and its complete element type can all be measured.
        variable_extent = kind == "array" and not typ.get("count")
        if not variable_extent:
            read(typ, "size", f"sizeof({value})")
        if kind == "array":
            # A pointer may have exactly the same width as the expected array.
            # Only an actual array differs in type from its decayed pointer.
            require(
                value,
                f"!__builtin_types_compatible_p(__typeof__({value}), __typeof__(&{value}[0]))",
            )
            if not variable_extent:
                read(typ, "count", f"sizeof({value}) / sizeof({value}[0])")
            field_type(typ["element"], value + "[0]")
        elif kind == "record":
            if typ["record"] not in records:
                raise ValueError(f"missing nested record definition for probe {value}")
            name = records[typ["record"]]["spelling"]
            if re.fullmatch(r"(?:struct |union )?[A-Za-z_]\w*", name):
                require(value, f"_Generic(({value}), {name}: 1, default: 0)")
            record(typ["record"], value)
        elif kind in ("int", "bool", "enum", "float"):
            wide = typ.get("size", 0) > 8 and kind in ("int", "enum")
            read(typ, "category", _SCALAR.format(expr=value, wide=_WIDE if wide else ""))
            scalars.append(typ)
            if kind == "enum":
                enum_values(typ)

    def record(key, member=None):
        if key in measured:
            return
        if key not in records:
            raise ValueError(f"missing record definition for probe {key}")
        rec = measured[key] = deepcopy(records[key])
        if rec.get("block_scope"):
            raise ValueError(f"record {key} is outside the scope of the file-level probe")
        typ = rec["spelling"]
        if not re.fullmatch(r"(?:struct |union )?[A-Za-z_]\w*", typ):
            if not member:
                raise ValueError(f"cannot name record for probe {key}")
            typ = f"__typeof__({member})"
        # Compare against a known union type using the build compiler's
        # classification, including for an unnamed nested payload.
        read(
            rec,
            "union",
            f"(__builtin_classify_type(*(({typ} *)0)) == "
            "__builtin_classify_type(*((union { unsigned value; } *)0)))",
        )
        read(rec, "size", f"sizeof({typ})")
        read(rec, "align", f"_Alignof({typ})")
        for field in rec["fields"]:
            name = field["name"]
            if not name:
                raise ValueError(f"cannot probe anonymous field in {typ}")
            if "bit_width" in field:
                if field["type"]["kind"] == "bool" and field["bit_width"] != 1:
                    raise ValueError(f"unsupported _Bool bitfield declared width in {typ}")
                if field["type"]["kind"] not in ("int", "bool", "enum"):
                    raise ValueError(f"unsupported bitfield type in {typ}")
                sign = {}
                value = f"(({typ} *)0)->{name}"
                read(sign, "signed", f"!(((__typeof__(((void)0, {value})))-1) > 0)")
                if field["type"]["kind"] == "enum":
                    enum_values(field["type"])
                bitfields.append((rec, typ, field, sign))
                continue
            read(field, "offset", f"offsetof({typ}, {name})")
            if field.get("anonymous_union_group"):
                read(field, "member_align", f"_Alignof(__typeof__((({typ} *)0)->{name}))")
            field_type(field["type"], f"(({typ} *)0)->{name}")

    for key in sorted(ids):
        record(key)
    identifiers = {name for _, name, _ in enums}
    for rec in measured.values():
        identifiers.update(field["name"] for field in rec["fields"] if field["name"])
        if rec.get("name"):
            identifiers.add(rec["name"])
    order, values = measure(
        command.compiler,
        command.input_name,
        command.flags,
        command.cwd,
        [e for _, _, e in expressions],
        undefines=identifiers,
    )
    for rec in measured.values():
        rec["endian"] = order
    for (dest, key, _), value in zip(expressions, values):
        dest[key] = value
    if bitfields:
        inputs = [(typ, f".{field['name']} = -1", rec["align"]) for rec, typ, field, _ in bitfields]
        blobs = measure_objects(
            command.compiler,
            command.input_name,
            command.flags,
            command.cwd,
            inputs,
            undefines=identifiers,
        )
        for (rec, _, field, sign), blob in zip(bitfields, blobs):
            if len(blob) != rec["size"] or not any(blob):
                raise ValueError("bitfield object payload has unsupported padding or empty bits")
            field["bit_mask"] = blob.hex()
            field["bit_width"] = sum(byte.bit_count() for byte in blob)
            field["type"]["signed"] = bool(sign["signed"])
            field["offset"] = next(i for i, byte in enumerate(blob) if byte)
        inputs = [
            (
                typ,
                f".{field['name']} = "
                + ("-1" if field["bit_width"] == 1 and sign["signed"] else "1"),
                rec["align"],
            )
            for rec, typ, field, sign in bitfields
        ]
        inputs.extend(
            (
                typ,
                f".{field['name']} = "
                + (
                    "-2"
                    if sign["signed"] and field["bit_width"] > 1
                    else "-1"
                    if sign["signed"]
                    else "1"
                ),
                rec["align"],
            )
            for rec, typ, field, sign in bitfields
        )
        blobs = measure_objects(
            command.compiler,
            command.input_name,
            command.flags,
            command.cwd,
            inputs,
            undefines=identifiers,
        )
        for index, ((rec, _, field, sign), blob) in enumerate(zip(bitfields, blobs)):
            mask = bytes.fromhex(field["bit_mask"])
            if (
                len(blob) != rec["size"]
                or sum(b.bit_count() for b in blob) != 1
                or any(b & ~m for b, m in zip(blob, mask))
            ):
                raise ValueError("bitfield object payload has unsupported bit representation")
            field["bit_one"] = blob.hex()
            negative = blobs[index + len(bitfields)]
            expected = (
                bytes(m ^ b for m, b in zip(mask, blob))
                if sign["signed"] and field["bit_width"] > 1
                else blob
            )
            if negative != expected:
                raise ValueError("signed bitfield representation is not two's complement")
    for rec in measured.values():
        if rec.get("anonymous_union"):
            groups = union_groups(rec["fields"])
            # Alternatives overlap at their starts. The later fields of a
            # struct alternative retain their individual measured offsets.
            if not groups or any(
                len({min(f["offset"] for f in arm) for arm in group.values()}) != 1
                for group in groups.values()
            ):
                raise ValueError("anonymous union member offsets are inconsistent")
            rec["anonymous_union_measured"] = True
    for value, outcome in shapes:
        if not outcome["valid"]:
            raise ValueError(f"{command.source}: incompatible array or record in probe for {value}")
    for typ in scalars:
        category = typ.pop("category")
        if category in (1, 2):
            typ["signed"] = category == 1
            if typ["kind"] != "enum":
                typ["kind"] = "int"
        elif category in (3, 4):
            typ["kind"] = "float" if category == 3 else "bool"
        else:
            raise ValueError(f"unsupported scalar in layout probe for {command.source}")
    for items, name, parts in enums:
        value = parts["low"] | (parts.get("high", 0) << 64)
        if parts["negative"]:
            value -= 1 << (128 if "high" in parts else 64)
        items[name] = value if -(1 << 63) <= value < (1 << 63) else str(value)
    return measured
