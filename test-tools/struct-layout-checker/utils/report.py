"""Exit status and report formatting shared by lint and check."""
import json


STATUSES = ("verified", "mismatch", "unverified")


def finding(status, code, message, path="", **extra):
    return dict(status=status, code=code, message=message, path=path, **extra)


def status(findings):
    """Incomplete evidence takes precedence even if a mismatch is also known."""
    states = {item["status"] for item in findings}
    return next((s for s in reversed(STATUSES) if s in states), "verified")


def summarize(findings, coverage, **details):
    return {"version": 1, "exit_code": {"unverified": 2, "mismatch": 1}.get(status(findings), 0),
            "coverage": coverage, "findings": findings, **details}


def render(report, output):
    if output == "json":
        print(json.dumps(report, indent=2))
        return
    for imp in report.get("imports", []):
        print(imp["status"], f"{imp['module']}.{imp['field']}", imp.get("wrapper", ""),
              imp.get("signature") or "")
        for record in imp.get("records", []):
            print(" ", record["path"], record["guest"], "->", record["native"])
    for item in report["findings"]:
        name = ".".join(item[k] for k in ("module", "field") if item.get(k))
        print(" ".join(filter(None, (item["code"], name, item["path"],
                                     item["message"], item.get("location")))))
    print(("PASS", "MISMATCH", "INCOMPLETE")[report["exit_code"]],
          " ".join(f"{k}={v}" for k, v in report["coverage"].items()))
