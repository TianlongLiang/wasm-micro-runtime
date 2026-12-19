"""Repeated template headers must retain independent nested record identities."""

import pytest

from utils.compiler.layouts import measure_records
from ..ast_helpers import extract


def test_repeated_header_enclosing_typedef_identity(tmp_path):
    header = tmp_path / "item.h"
    header.write_text("typedef struct { struct { ELEMENT value; } item; } NAME;\n")
    facts = extract(
        tmp_path,
        """
#define ELEMENT unsigned
#define NAME First
#include "item.h"
#undef ELEMENT
#undef NAME
#define ELEMENT long
#define NAME Second
#include "item.h"
""",
    )
    records = {r["name"]: r for r in facts["records"] if r["name"] in ("First", "Second")}
    first = records["First"]["fields"][0]["type"]["record"]
    second = records["Second"]["fields"][0]["type"]["record"]
    assert first != second
    by_id = {r["id"]: r for r in facts["records"]}
    assert by_id[first]["fields"][0]["type"]["size"] == 4
    assert by_id[second]["fields"][0]["type"]["size"] == 8


def test_duplicate_record_identity_cannot_be_measured():
    with pytest.raises(ValueError, match="ambiguous record identity"):
        measure_records({"records": [{"id": "same"}, {"id": "same"}]}, {"same"}, None)


def test_unrelated_identity_collision_does_not_block_measurement(monkeypatch):
    from types import SimpleNamespace
    from utils.compiler import layouts

    monkeypatch.setattr(layouts, "measure", lambda *a, **kw: ("little", [0, 4, 4]))
    unit = {
        "records": [
            {"id": "same"},
            {"id": "same"},
            {"id": "good", "name": "Good", "spelling": "struct Good", "fields": []},
        ]
    }
    command = SimpleNamespace(compiler="cc", input_name="good.c", flags=[], cwd=".")
    assert measure_records(unit, {"good"}, command)["good"]["size"] == 4
