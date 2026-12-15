"""Compare typed guest and native memory representations."""
from report import finding


def compare_record(guest, native, contract):
    """Compare typed compiler facts, retaining missing evidence as unverified.

    Record maps in ``guest_records`` and ``native_records`` resolve declaration
    identities. Field mappings and representation exceptions belong to one
    record and are never propagated to unrelated nested records.
    """
    findings = []
    visited = set()
    guest_records = contract.get("guest_records", {})
    native_records = contract.get("native_records", {})
    current_locations = {}

    def issue(status, code, path, expected=None, actual=None, message=None):
        findings.append(finding(status, code, message or
                                f"guest={expected!r} native={actual!r}",
                                path=path, expected=expected, actual=actual,
                                **current_locations))

    def equal(code, path, g, n):
        if g is None or n is None:
            issue("unverified", "LAYOUT_EVIDENCE", path, g, n)
        elif g != n:
            issue("mismatch", code, path, g, n)

    def typ(g, n, path, representation=None):
        equal("LAYOUT", path, g.get("size"), n.get("size"))
        gk, nk = g.get("kind"), n.get("kind")
        if representation == "wasm32_offset":
            if (gk != "pointer" or nk != "int" or g.get("size") != 4
                    or n.get("size") != 4 or n.get("signed") is not False):
                issue("mismatch", "LAYOUT_REPRESENTATION", path,
                      "wasm32 pointer -> unsigned 32-bit offset", (g, n))
            return
        if representation is not None:
            issue("unverified", "LAYOUT_REPRESENTATION", path,
                  message=f"Unsupported representation {representation!r}")
        if gk != nk:
            issue("mismatch", "LAYOUT_TYPE", path, gk, nk)
            return
        if gk in ("int", "enum"):
            equal("LAYOUT_SIGNEDNESS", path, g.get("signed"), n.get("signed"))
            if gk == "enum":
                equal("LAYOUT_ENUM", path, g.get("values"), n.get("values"))
        elif gk == "bool":
            if g.get("size") != 1 or n.get("size") != 1:
                issue("unverified", "LAYOUT_UNSUPPORTED", path,
                      message="Boolean representation outside supported byte bool")
        elif gk == "float":
            # IEEE format is determined by the supported compiler profile.
            if g.get("size") not in (4, 8) or n.get("size") not in (4, 8):
                issue("unverified", "LAYOUT_UNSUPPORTED", path,
                      message="Floating point format outside supported f32/f64")
        elif gk == "array":
            equal("LAYOUT_EXTENT", path, g.get("count"), n.get("count"))
            if not isinstance(g.get("count"), int) or g["count"] <= 0:
                issue("unverified", "LAYOUT_UNSUPPORTED", path,
                      message="Flexible or unknown array extent")
            typ(g.get("element", {}), n.get("element", {}), path + "[]")
        elif gk == "record":
            gr = guest_records.get(g.get("record"))
            nr = native_records.get(n.get("record"))
            if gr is None or nr is None:
                issue("unverified", "LAYOUT_EVIDENCE", path,
                      message="Nested record declaration unavailable")
            else:
                rec(gr, nr, path, {})
        elif gk == "pointer":
            issue("unverified", "LAYOUT_POINTER", path,
                  message="Embedded address requires an explicit representation")
        else:
            issue("unverified", "LAYOUT_UNSUPPORTED", path, gk, nk)

    def rec(g, n, path, mapping):
        identity = (g.get("id", id(g)), n.get("id", id(n)))
        if identity in visited:
            return
        visited.add(identity)
        previous_locations = dict(current_locations)
        current_locations.update(guest_location=g.get("location"),
                                 native_location=n.get("location"))
        if g.get("union") or n.get("union"):
            issue("unverified", "LAYOUT_UNSUPPORTED", path,
                  message="Union selection and representation are unmodeled")
        for key, code in (("size", "LAYOUT"), ("align", "LAYOUT_ALIGNMENT"),
                          ("endian", "LAYOUT_ENDIAN")):
            if key == "align" and contract.get("dwarf") and (g.get(key) is None or n.get(key) is None):
                continue
            equal(code, path + ("." + key if path else key), g.get(key), n.get(key))
        gfields = g.get("fields")
        nfields = n.get("fields")
        if gfields is None or nfields is None:
            issue("unverified", "LAYOUT_EVIDENCE", path, gfields, nfields)
            current_locations.clear()
            current_locations.update(previous_locations)
            return
        field_map = mapping.get("fields", {})
        representations = mapping.get("representations", {})
        guest_names = {f["name"] for f in gfields}
        native_by_name = {f["name"]: f for f in nfields}
        if len(native_by_name) != len(nfields) or len(guest_names) != len(gfields):
            issue("unverified", "LAYOUT_EVIDENCE", path,
                  message="Ambiguous anonymous or duplicate fields")
        if set(field_map) - guest_names or set(representations) - guest_names:
            issue("mismatch", "CONTRACT_FIELD", path,
                  message="Mapping refers to an absent guest field")
        used = set()
        for gf in gfields:
            name = gf["name"]
            nf = native_by_name.get(field_map.get(name, name))
            child_path = path + "." + name if path else name
            if nf is None:
                issue("mismatch", "LAYOUT_FIELD", child_path, name, None)
                continue
            if nf["name"] in used:
                issue("mismatch", "CONTRACT_FIELD", child_path,
                      message="Field mapping is not one-to-one")
            used.add(nf["name"])
            if "bit_width" in gf or "bit_width" in nf:
                issue("unverified", "LAYOUT_UNSUPPORTED", child_path,
                      message="Bitfield representation is unmodeled")
            equal("LAYOUT", child_path, gf.get("offset"), nf.get("offset"))
            typ(gf.get("type", {}), nf.get("type", {}), child_path,
                representations.get(name))
        for name in sorted(set(native_by_name) - used):
            issue("mismatch", "LAYOUT_FIELD", path + "." + name if path else name,
                  None, name)
        current_locations.clear()
        current_locations.update(previous_locations)

    rec(guest, native, contract.get("path", ""), contract)
    return findings
