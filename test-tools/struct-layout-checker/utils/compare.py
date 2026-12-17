"""Compare typed guest and native memory representations."""
from .report import finding


def compare_record(guest, native, path="", *, guest_records=None, native_records=None,
                   offset_fields=()):
    """Compare fields in declaration order, including nested C records."""
    findings = []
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

    def typ(g, n, path, offset=False):
        equal("LAYOUT", path, g.get("size"), n.get("size"))
        gk, nk = g.get("kind"), n.get("kind")
        if offset:
            if (gk != "pointer" or nk != "int" or g.get("size") != 4
                    or n.get("size") != 4 or n.get("signed") is not False):
                issue("mismatch", "LAYOUT_REPRESENTATION", path,
                      "wasm32 pointer -> unsigned 32-bit offset", (g, n))
            return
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
            # These Clang targets use IEEE f32 and f64.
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
            gr = (guest_records or {}).get(g.get("record"))
            nr = (native_records or {}).get(n.get("record"))
            if gr is None or nr is None:
                issue("unverified", "LAYOUT_EVIDENCE", path,
                      message="Nested record declaration unavailable")
            else:
                rec(gr, nr, path)
        elif gk == "pointer":
            issue("unverified", "LAYOUT_POINTER", path,
                  message="Embedded address has no observed application-offset conversion")
        else:
            issue("unverified", "LAYOUT_UNSUPPORTED", path, gk, nk)

    def rec(g, n, path, offsets=()):
        previous_locations = dict(current_locations)
        current_locations.update(guest_location=g.get("location"),
                                 native_location=n.get("location"))
        if g.get("union") or n.get("union"):
            issue("unverified", "LAYOUT_UNSUPPORTED", path,
                  message="Union selection and representation are unmodeled")
        for key, code in (("size", "LAYOUT"), ("align", "LAYOUT_ALIGNMENT"),
                          ("endian", "LAYOUT_ENDIAN")):
            equal(code, path + ("." + key if path else key), g.get(key), n.get(key))
        gfields = g.get("fields")
        nfields = n.get("fields")
        if gfields is None or nfields is None:
            issue("unverified", "LAYOUT_EVIDENCE", path, gfields, nfields)
            current_locations.clear()
            current_locations.update(previous_locations)
            return
        if len(gfields) != len(nfields):
            issue("mismatch", "LAYOUT_FIELD", path, len(gfields), len(nfields))
        for gf, nf in zip(gfields, nfields):
            name = gf["name"]
            child_path = path + "." + name if path else name
            if not name or not nf["name"]:
                issue("unverified", "LAYOUT_EVIDENCE", child_path,
                      message="Anonymous field")
            offset = nf["name"] in offsets and gf["type"]["kind"] == "pointer"
            if not offset:
                equal("LAYOUT_FIELD", child_path, name, nf["name"])
            if "bit_width" in gf or "bit_width" in nf:
                issue("unverified", "LAYOUT_UNSUPPORTED", child_path,
                      message="Bitfield representation is unmodeled")
            equal("LAYOUT", child_path, gf.get("offset"), nf.get("offset"))
            typ(gf["type"], nf["type"], child_path, offset)
        current_locations.clear()
        current_locations.update(previous_locations)

    rec(guest, native, path, offset_fields)
    return findings
