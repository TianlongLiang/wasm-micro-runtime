"""Render the CLI report as text or versioned JSON."""

import json


def render(report, output):
    if output == "json":
        print(json.dumps(report, indent=2))
        return
    for module in report.get("modules", []):
        print("APP", module["guest_target"], module["wasm"])
        render(module, output)
    if report.get("scope") == "layout":
        print("Shared record layouts only. Native registrations and wrappers are unchecked.")
    records = list(report.get("shared_records", []))
    for imp in report.get("imports", []):
        records.extend(imp.get("records", []))
    if any(r.get("union_layout_only") for r in records):
        print("Union checks cover layout only. Active member selection is unchecked.")
    for imp in report.get("imports", []):
        print(
            " ".join(
                filter(
                    None,
                    (
                        imp["status"],
                        f"{imp['module']}.{imp['field']}",
                        imp.get("wrapper"),
                        imp.get("signature"),
                    ),
                )
            )
        )
        for note in imp.get("notes", []):
            print(" ", note["path"], note["message"])
        for record in imp.get("records", []):
            print(" ", record["path"], record["guest"], "->", record["native"])
    for record in report.get("shared_records", []):
        print("header", record["guest"], "->", record["native"])
    for item in report["findings"]:
        name = ".".join(item[k] for k in ("module", "field") if item.get(k))
        print(
            " ".join(
                filter(
                    None, (item["code"], name, item["path"], item["message"], item.get("location"))
                )
            )
        )
        if item.get("also_affects"):
            print("  Also affects", ", ".join(item["also_affects"]))
    for item in report.get("waived", []):
        print(
            "WAIVED",
            item["code"],
            f"{item['module']}.{item['field']}",
            item["path"],
            item["reason"],
        )
    print(
        ("PASS", "MISMATCH", "INCOMPLETE")[report["exit_code"]],
        " ".join(f"{k}={v}" for k, v in report["coverage"].items()),
    )
