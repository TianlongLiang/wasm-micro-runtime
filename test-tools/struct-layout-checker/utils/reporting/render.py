"""Render the CLI report as text or versioned JSON."""

import json


def render(report, output):
    if output == "json":
        print(json.dumps(report, indent=2))
        return
    if report.get("scope") == "interface":
        print("SCOPE Declared interface only. Native wrapper bodies unchecked.")
    elif report.get("scope") == "implementation":
        print("SCOPE Implementation-aware check. Includes inferred native memory uses.")
    for side, drivers in report.get("compilers", {}).items():
        for driver in drivers:
            name = driver["executable"]
            if driver["mapped"]:
                name = f"{driver['recorded_executable']} -> {name}"
            release = (driver.get("version") or "version unavailable").splitlines()[0]
            print("COMPILER", side, name, release)
            if driver.get("version_error"):
                print(" ", driver["version_error"])
    statements = report.get("stated_registrations", [])
    if report.get("scope") == "lint":
        statements = [
            p["registration_statement"]
            for p in report.get("providers", [])
            if p.get("registration_statement")
        ]
    seen = set()
    for statement in statements:
        key = statement["module"], statement["table"], statement["location"]
        if key not in seen:
            print("STATED", *key, statement["reason"])
            seen.add(key)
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
                        (
                            f"call_abi={imp['call_abi']} shared_memory={imp['shared_memory']}"
                            if "call_abi" in imp
                            else None
                        ),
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
        if state := item.get("baseline_status"):
            print(state.upper(), end=" ")
        if level := item.get("level"):
            print(f"[{level}]", end=" ")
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
    label = ("PASS", "MISMATCH", "INCOMPLETE")[report["exit_code"]]
    if baseline := report.get("baseline"):
        label = "BASELINE " + label
        for note in baseline.get("toolchain_notes", []):
            print("NOTE", note)
        if not baseline.get("invalid"):
            if "modules" not in report:
                for item in baseline["resolved_findings"]:
                    print("RESOLVED", item["code"], item["path"], item["message"])
            print(
                "BASELINE",
                *(
                    f"{key}={baseline[key]}"
                    for key in ("new", "changed", "unchanged", "resolved", "original_exit_code")
                ),
            )
    print(
        label,
        " ".join(f"{k}={v}" for k, v in report["coverage"].items()),
    )
