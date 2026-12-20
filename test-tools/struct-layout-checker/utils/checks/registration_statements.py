"""Match a reviewer's statement to exactly one unresolved registration site."""

from collections import defaultdict
from pathlib import Path
from typing import NamedTuple

from ..compiler.path_mapping import source_position
from ..reporting.findings import finding
from ..reporting.review_file import read_review_file


class Registration(NamedTuple):
    unit: dict
    call: dict
    source: dict | None
    table: dict | None
    gap: tuple | None


def read_statements(path):
    path = Path(path)
    entries = read_review_file(path)
    if not isinstance(entries, list):
        raise ValueError("registration statements must be a JSON array")
    required = {"source", "module", "table", "reason"}
    allowed = required | {"line", "column", "table_source", "mode", "count"}
    for i, rule in enumerate(entries, 1):
        if (
            not isinstance(rule, dict)
            or not required <= rule.keys() <= allowed
            or any(
                not isinstance(rule[k], str) or not rule[k].strip()
                for k in (required | {"table_source"}) & rule.keys()
            )
            or any(
                type(rule[k]) is not int or rule[k] <= 0
                for k in {"line", "column", "count"} & rule.keys()
            )
            or ("column" in rule and "line" not in rule)
            or rule.get("mode", "normal") not in ("normal", "raw")
        ):
            raise ValueError(
                f"invalid registration statement {i}, expected source, module, table, reason "
                "and optional line, column, table_source, count and mode"
            )
        for key in ("source", "table_source"):
            if key in rule:
                rule[key] = str((path.parent / rule[key]).resolve())
    return entries


def _matches(rule, registration):
    if not registration.gap:
        return False
    call = registration.call
    if call["module"] and rule["module"] != call["module"]:
        return False
    if call["table"] and rule["table"] != call["table"]:
        return False
    # A single statement cannot enumerate the modules of an unknown loop.
    if call.get("loop_rejection") and not call["module"]:
        return False
    for site in (source_position(registration.unit, call["location"]), call.get("helper_site")):
        if not isinstance(site, tuple):
            continue
        path, line, column = site
        if (
            str(path) == rule["source"]
            and ("line" not in rule or int(line) == rule["line"])
            and ("column" not in rule or int(column) == rule["column"])
        ):
            return True
    return False


def _bind(rule, registration, tables):
    # A statement supplies missing operands. It cannot replace known ones
    # or bypass the ordinary table, sort, precedence and wrapper checks.
    call = registration.call
    mode = call["mode"]
    if mode == "candidate":
        mode = rule.get("mode", "normal")
    elif mode != rule.get("mode", mode):
        return None
    if registration.table:
        choices = [(registration.source, registration.table)]
    else:
        choices = [
            pair
            for (_, name), candidates in tables.items()
            if name == rule["table"]
            for pair in candidates
        ]
    if "table_source" in rule:
        choices = [
            (unit, table)
            for unit, table in choices
            if str(Path(unit["source"]).resolve()) == rule["table_source"]
        ]
    if len(choices) != 1:
        return None
    source, table = choices[0]
    count = call["count"]
    if count is None:
        count = rule.get("count", len(table["rows"]))
    if count != rule.get("count", count) or not 0 < count <= len(table["rows"]):
        return None
    evidence = dict(rule, count=count, mode=mode, location=call["location"])
    stated = dict(
        call,
        mode=mode,
        module=rule["module"],
        table=rule["table"],
        count=count,
        registration_statement=evidence,
    )
    return Registration(registration.unit, stated, source, table, None)


def apply_statements(registrations, tables, statements, findings):
    """Resolve one-to-one matches. Overlapping rules must never pick a winner."""
    candidates, unique = defaultdict(list), set()
    for index, rule in enumerate(statements):
        sites = [i for i, item in enumerate(registrations) if _matches(rule, item)]
        for site in sites:
            candidates[site].append(index)
        if len(sites) == 1:
            unique.add(index)
    used = set()
    for i, matches in candidates.items():
        if len(matches) == 1 and matches[0] in unique:
            index = matches[0]
            bound = _bind(statements[index], registrations[i], tables)
            if bound:
                registrations[i] = bound
                used.add(index)
    for index, rule in enumerate(statements):
        if index not in used:
            findings.append(
                finding(
                    "unverified",
                    "REGISTRATION_UNUSED",
                    f"Statement {index + 1} for {rule['module']} / {rule['table']} "
                    "does not uniquely match an unresolved call and compatible table",
                    location=rule["source"],
                )
            )
