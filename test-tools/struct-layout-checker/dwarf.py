"""Read ELF and Wasm debug info into the same layout facts as the AST reader."""
from pathlib import Path
import re

from extract import run


def _entries(text):
    """Index debug entries by offset. Indentation determines child ownership."""
    entries, stack = {}, []
    for line in text.splitlines():
        header = re.match(r"^(0x\w+):(\s+)DW_TAG_(\w+)", line)
        if header:
            offset, indent, tag = header.groups()
            entry = {"tag": tag, "children": []}
            entries[int(offset, 16)] = entry
            while stack and stack[-1][0] >= len(indent):
                stack.pop()
            if stack:
                stack[-1][1]["children"].append(entry)
            stack.append((len(indent), entry))
            continue
        attr = re.match(r"\s+DW_AT_(\w+)\s+\((.*)\)", line)
        if attr and stack:
            key, value = attr.groups()
            if key == "type":
                value = value.split()[0]  # The type name after the offset is descriptive.
            if re.fullmatch(r"-?(0x[0-9a-fA-F]+|\d+)", value):
                value = int(value, 0)
            stack[-1][1][key] = value.strip('"') if isinstance(value, str) else value
    return entries


def _extent(subrange):
    if "count" in subrange:
        return subrange["count"]
    if "upper_bound" in subrange:
        return subrange["upper_bound"] - subrange.get("lower_bound", 0) + 1


def _type(ref, entries, seen=frozenset()):
    if ref not in entries or ref in seen:
        return {"kind": "unknown"}
    die = entries[ref]
    tag = die["tag"]

    def underlying():
        return _type(die.get("type"), entries, seen | {ref})

    if tag in ("typedef", "const_type", "volatile_type", "restrict_type"):
        return underlying()
    size = die.get("byte_size")
    if tag == "array_type":
        element = underlying()
        dimensions = [_extent(d) for d in die["children"] if d["tag"] == "subrange_type"]
        if not dimensions:
            return {"kind": "unknown"}
        for count in reversed(dimensions):
            size = count * element["size"] if isinstance(count, int) and element.get("size") else None
            element = {"kind": "array", "size": size, "element": element, "count": count}
        return element
    if tag == "structure_type":
        return {"kind": "record", "size": size, "record": die.get("name")}
    if tag == "enumeration_type":
        values = {v["name"]: v["const_value"] for v in die["children"] if v["tag"] == "enumerator"}
        return {"kind": "enum", "size": size, "values": values,
                "signed": underlying().get("signed", _signed(die))}
    if tag == "base_type":
        kind = {"DW_ATE_boolean": "bool", "DW_ATE_float": "float"}.get(die.get("encoding"), "int")
        return {"kind": kind, "size": size, "signed": _signed(die)}
    return {"kind": "pointer" if tag == "pointer_type" else "unknown", "size": size}


def _signed(die):
    encoding = die.get("encoding")
    if encoding in ("DW_ATE_signed", "DW_ATE_signed_char"):
        return True
    if encoding in ("DW_ATE_unsigned", "DW_ATE_unsigned_char"):
        return False


def read_layouts(path, dwarfdump):
    with Path(path).open("rb") as obj:
        header = obj.read(6)
    if header.startswith(b"\x00asm"):
        endian = "little"
    elif header.startswith(b"\x7fELF"):
        endian = {1: "little", 2: "big"}[header[5]]
    else:
        raise ValueError(f"{path}: expected ELF or Wasm")

    entries = _entries(run([dwarfdump, "--debug-info", path]))
    records = {}
    for die in entries.values():
        name = die.get("name")
        if die["tag"] != "structure_type" or not name or "byte_size" not in die:
            continue
        fields = []
        for member in die["children"]:
            if member["tag"] != "member":
                continue
            offset = member.get("data_member_location")
            field = {"name": member.get("name", ""), "type": _type(member.get("type"), entries),
                     "offset": offset if isinstance(offset, int) else None}
            if "bit_size" in member:
                field["bit_width"] = member["bit_size"]
            fields.append(field)
        record = {"id": name, "size": die["byte_size"], "align": die.get("alignment"),
                  "endian": endian, "fields": fields}
        if name in records and records[name] != record:
            # A name alone cannot select between incompatible declarations.
            record["fields"] = None
        records[name] = record
    return records
