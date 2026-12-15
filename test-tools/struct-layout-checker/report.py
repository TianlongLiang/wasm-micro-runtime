"""Exit policy and presentation shared by lint and check."""
import json


STATUSES = ("verified", "mismatch", "unverified")


def finding(status, code, message, path="", **extra):
    return dict(status=status, code=code, message=message, path=path, **extra)


def status(findings):
    """Incomplete evidence takes precedence even if a mismatch is also known."""
    states = {item["status"] for item in findings}
    return next((s for s in reversed(STATUSES) if s in states), "verified")


def summarize(findings, coverage, **details):
    return {"version": 1, "exit_code": STATUSES.index(status(findings)),
            "coverage": coverage, "findings": findings, **details}


def render(report, output, quiet=False):
    if output == "json":
        print(json.dumps(report, sort_keys=True, indent=2))
        return
    if not quiet:
        for imp in report.get("imports", []):
            name = f"#{imp['ordinal']} {imp['module']}.{imp['field']}"
            if "exclusion" in imp:
                print(name, "excluded", imp["exclusion"])
                continue
            provider, wrapper = imp.get("provider", {}), imp.get("wrapper") or {}
            shape = "(" + ", ".join(imp["params"]) + ") -> " + (", ".join(imp["results"]) or "void")
            print(name, shape, provider.get("signature") or "(no signature)",
                  wrapper.get("name", "(unresolved)"),
                  *(f"{key}={imp[key]}" for key in ("call", "prototype", "memory")))
            for record in imp.get("records", []):
                print(" ", record["path"], record["guest"], "->", record["native"])
            if "bounds" in imp:
                print(" ", imp["bounds"])
    for item in report["findings"]:
        if quiet and item["status"] in ("verified", "not_applicable"):
            continue
        name = ".".join(item[k] for k in ("module", "field") if item.get(k))
        print(" ".join(filter(None, (item["code"], name, item["path"],
                                     item["message"], item.get("location")))))
    print(("PASS", "MISMATCH", "INCOMPLETE")[report["exit_code"]],
          " ".join(f"{k}={v}" for k, v in report["coverage"].items()))
