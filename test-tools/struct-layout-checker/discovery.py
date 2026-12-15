"""Shared-header discovery for the legacy source diagnostic.

Only the full checker knows which registrations the guest actually uses.
"""
from pathlib import Path

from extract import extract
from signatures import decode


def discover_structs(source_path, include_dirs, flags=()):
    source = Path(source_path).resolve()
    includes = list(include_dirs) + [Path(__file__).resolve().parents[2] / "core/iwasm/include"]
    unit = extract("native", source, [*flags, *["-I" + str(d) for d in includes]])
    records = {r["id"]: r for r in unit["records"]}
    functions = {f["name"]: f for f in unit["functions"]}
    selected, unchecked = {}, []
    for table in unit["tables"]:
        for row in table["rows"]:
            fn = functions.get(row["function"])
            if not fn or not row["signature_known"]:
                raise ValueError(f"unresolved entry at {row['location']}")
            for index, code in enumerate(decode(row["signature"], {"reference_types": True})["codes"]):
                if code != "*":
                    continue
                if index + 1 >= len(fn["params"]):
                    raise ValueError(f"missing parameter at {row['location']}")
                typ = fn["params"][index + 1]
                rec = records.get(typ.get("pointee", {}).get("record"))
                if not rec:
                    unchecked.append({"func_name": fn["name"], "param_idx": index,
                                      "param_type": typ["spelling"]})
                    continue
                header = Path(rec["location"].rsplit(":", 2)[0]).resolve()
                if header == source or not rec["name"] or rec["union"]:
                    raise ValueError("source mode needs a shared header and named record, use check")
                selected[rec["id"]] = {"struct_name": rec["name"], "spelling": rec["spelling"],
                                       "header_path": str(header), "from_func": fn["name"],
                                       "from_export": row["name"]}
    return list(selected.values()), unchecked
