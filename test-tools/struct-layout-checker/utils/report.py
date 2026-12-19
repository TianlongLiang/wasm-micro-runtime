"""Exit status and report formatting for all checker commands."""
import json


STATUSES = ("verified", "unverified", "mismatch")


def finding(status, code, message, path="", **extra):
    return dict(status=status, code=code, message=message, path=path, **extra)


def status(findings):
    """A confirmed mismatch always fails the gate, including mixed reports."""
    states = {item["status"] for item in findings}
    return next((s for s in reversed(STATUSES) if s in states), "verified")


def exit_code(findings, modules=()):
    codes = {r["exit_code"] for r in modules}
    codes.add({"unverified": 2, "mismatch": 1}.get(status(findings), 0))
    return 1 if 1 in codes else 2 if 2 in codes else 0


def summarize(findings, coverage, **details):
    # Classify each import before grouping repeated plain-char mismatches.
    grouped, records = [], {}
    for item in findings:
        key = item.get("guest_location"), item.get("native_location")
        if item["code"] == "CHAR_SIGNEDNESS" and all(key):
            if key in records:
                if item.get("field"):
                    name = f"{item['module']}.{item['field']}"
                    others = records[key].setdefault("also_affects", [])
                    if name not in others:
                        others.append(name)
                continue
            records[key] = item = dict(item)
        grouped.append(item)
    return {"version": 1, "exit_code": exit_code(findings, details.get("modules", [])),
            "coverage": {"native_records_probed": 0, **coverage},
            "findings": grouped, "imports": [], "waived": [], **details}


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
        print(" ".join(filter(None, (imp["status"], f"{imp['module']}.{imp['field']}",
                                     imp.get("wrapper"), imp.get("signature")))))
        for note in imp.get("notes", []):
            print(" ", note["path"], note["message"])
        for record in imp.get("records", []):
            print(" ", record["path"], record["guest"], "->", record["native"])
    for record in report.get("shared_records", []):
        print("header", record["guest"], "->", record["native"])
    for item in report["findings"]:
        name = ".".join(item[k] for k in ("module", "field") if item.get(k))
        print(" ".join(filter(None, (item["code"], name, item["path"],
                                     item["message"], item.get("location")))))
        if item.get("also_affects"):
            print("  Also affects", ", ".join(item["also_affects"]))
    for item in report.get("waived", []):
        print("WAIVED", item["code"], f"{item['module']}.{item['field']}", item["path"], item["reason"])
    print(("PASS", "MISMATCH", "INCOMPLETE")[report["exit_code"]],
          " ".join(f"{k}={v}" for k, v in report["coverage"].items()))
