"""Aggregate per-import findings and preserve mismatch precedence."""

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
        # Candidate findings stay separate so exact import waivers cannot
        # hide another provider's uncertain evidence or a confirmed mismatch.
        if item["code"] == "CHAR_SIGNEDNESS" and item["status"] == "mismatch" and all(key):
            if key in records:
                if item.get("field"):
                    name = f"{item['module']}.{item['field']}"
                    others = records[key].setdefault("also_affects", [])
                    if name not in others:
                        others.append(name)
                continue
            records[key] = item = dict(item)
        grouped.append(item)
    return {
        "version": 1,
        "exit_code": exit_code(findings, details.get("modules", [])),
        "coverage": {"native_records_probed": 0, **coverage},
        "findings": grouped,
        "imports": [],
        "waived": [],
        **details,
    }
