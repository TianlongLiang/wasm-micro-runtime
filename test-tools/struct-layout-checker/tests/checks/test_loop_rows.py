"""Registration loops retain immutable row aliases and harmless trace calls."""

import pytest

from utils.checks.bindings import providers
from ..ast_helpers import extract
from .test_table_registration import REAL


@pytest.mark.parametrize(
    "row", ["const struct Module *row = &modules[i];", "const struct Module row = modules[i];"]
)
@pytest.mark.parametrize("trace", ["", "log_error(name);", "log_error(ACCESS.name);"])
def test_immutable_loop_row_and_trace(tmp_path, row, trace):
    access = "row->" if "*row" in row else "row."
    text = REAL.replace(
        "const char *name=modules[i].name;",
        row + " const char *name=" + access + "name;" + trace.replace("ACCESS.", access),
    )
    text = text.replace("modules[i].get(&table)", access + "get(&table)")
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors, errors
    assert len(rows) == 2


@pytest.mark.parametrize(
    "statement",
    [
        "row = &modules[0];",
        "row++;",
        "if (i) continue;",
        "if (i) return 1;",
        "log_error((const char *)&row);",
        "mutate(row);",
    ],
)
def test_loop_row_changes_and_exits_are_unverified(tmp_path, statement):
    text = REAL.replace(
        "int register_all(void)",
        "extern void mutate(const struct Module *); int register_all(void)",
    )
    text = text.replace(
        "const char *name=modules[i].name;",
        "const struct Module *row=&modules[i]; const char *name=row->name; " + statement,
    )
    text = text.replace("modules[i].get(&table)", "row->get(&table)")
    rows, errors = providers([extract(tmp_path, text)])
    assert errors
    assert not rows


def test_trace_before_getter_without_alias(tmp_path):
    rows, errors = providers(
        [
            extract(
                tmp_path,
                REAL.replace(
                    "count=modules[i].get(&table);",
                    "log_error(name); count=modules[i].get(&table);",
                ),
            )
        ]
    )
    assert len(rows) == 2
    assert not errors, errors


@pytest.mark.parametrize(
    "change,kind",
    [
        ("if (i) continue;", "ContinueStmt"),
        ("count++;", "UnaryOperator"),
        ("log_error((const char *)&count);", "CallExpr"),
        ("const struct Module *unused = &modules[i++];", "DeclStmt"),
    ],
)
def test_loop_rejection_names_the_first_unsupported_statement(tmp_path, change, kind):
    source = REAL.replace(
        "count=modules[i].get(&table);", change + "\n  count=modules[i].get(&table);"
    )
    rows, errors = providers([extract(tmp_path, source)])
    assert not rows
    reason = next(e["message"] for e in errors if e["code"] == "PROVIDER_DYNAMIC")
    assert kind in reason and "fixture.c:" in reason


def test_failure_path_rejection_reports_the_mutation(tmp_path):
    source = REAL.replace("log_error(name);", "log_error(name);\n   count++;")
    rows, errors = providers([extract(tmp_path, source)])
    assert not rows
    reason = next(e["message"] for e in errors if e["code"] == "PROVIDER_DYNAMIC")
    assert "UnaryOperator" in reason and "fixture.c:" in reason
