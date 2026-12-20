"""Prove indirect getter outputs from a complete, immutable column."""

import pytest

from utils.checks.bindings import providers

from ..ast_helpers import NATIVE_SYMBOL, REGISTRATION, extract

COLUMN = """
static NativeSymbol alternate[] = {{"state",wrapper,"(*~)i",0}};
static unsigned first(NativeSymbol **out) { *out = table; return 1; }
static unsigned second(NativeSymbol **out) { *out = alternate; return 1; }
struct Entry { int tag; unsigned (*fetch)(NativeSymbol **); };
static const struct Entry entries[] = {
    {.tag=71, .fetch=first}, {.fetch=second, .tag=45}
};
static int inspect(const NativeSymbol *rows) { return rows[0].func_ptr != 0; }
int query(unsigned index) {
    NativeSymbol *p;
    unsigned count = entries[index].fetch(&p);
    USE
    return count && inspect(p);
}
void install(void) {
    wasm_runtime_register_natives("first", table, 1);
    wasm_runtime_register_natives("second", alternate, 1);
}
"""


@pytest.mark.parametrize(
    "use,valid",
    [
        ("", True),
        ("if (inspect(p)) return 1;", True),
        ("p[0].func_ptr = 0;", False),
        ("NativeSymbol *saved=p; saved->symbol=0;", False),
        ("extern void change(NativeSymbol *); change(p);", False),
    ],
)
def test_const_function_column_tracks_every_possible_origin(tmp_path, use, valid):
    source = REGISTRATION + COLUMN.replace("USE", use)
    rows, errors = providers([extract(tmp_path, source)])
    if valid:
        assert not errors and len(rows) == 2
    else:
        assert not rows and any(f["code"] == "TABLE_DYNAMIC" for f in errors)


@pytest.mark.parametrize(
    "old,new",
    [
        ("static const struct Entry", "static struct Entry"),
        (".fetch=second", ".fetch=0"),
        ("entries[]", "entries[3]"),
        ("*out = alternate;", "if (out) *out = alternate;"),
        ("*out = alternate;", "out[0]->symbol = 0;"),
    ],
)
def test_incomplete_or_mutable_column_cannot_supply_a_getter(tmp_path, old, new):
    source = REGISTRATION + COLUMN.replace("USE", "").replace(old, new)
    if old == "static const struct Entry":
        source += "\nvoid alter(void) { entries[0].fetch = 0; }"
    _, errors = providers([extract(tmp_path, source)])
    assert errors


def test_column_requires_definitions_in_the_selection(tmp_path):
    start, end = COLUMN.index("static unsigned first"), COLUMN.index("struct Entry")
    caller = COLUMN[:start] + """
unsigned first(NativeSymbol **);
unsigned second(NativeSymbol **);
""" + COLUMN[end:]
    # Keep the two arrays external so each getter can select one of them.
    source = (REGISTRATION + caller.replace("USE", "")).replace(
        "static NativeSymbol", "NativeSymbol"
    )
    unit = extract(tmp_path, source)
    assert providers([unit])[1]
    other = tmp_path / "other"
    other.mkdir()
    definitions = extract(
        other,
        NATIVE_SYMBOL
        + "extern NativeSymbol table[],alternate[];"
        + COLUMN[start:end].replace("static unsigned", "unsigned"),
    )
    rows, errors = providers([unit, definitions])
    assert not errors and len(rows) == 2


@pytest.mark.parametrize(
    "selection,valid",
    [
        ("const struct Entry *r = &entries[index];", True),
        ("const struct Entry *r = &entries[index]; if (index) r=unknown();", False),
        ("const struct Entry *r = unknown();", False),
    ],
)
def test_row_pointer_must_still_resolve_to_the_constant_array(tmp_path, selection, valid):
    source = (
        COLUMN.replace("USE", "")
        .replace("int query", "extern const struct Entry *unknown(void); int query")
        .replace("unsigned count = entries[index].fetch", selection + " unsigned count = r->fetch")
    )
    rows, errors = providers([extract(tmp_path, REGISTRATION + source)])
    assert bool(errors) != valid
    if valid:
        assert len(rows) == 2


def test_indirect_status_getters_still_require_both_outputs(tmp_path):
    source = COLUMN.replace("USE", "").replace(
        "NativeSymbol **out", "NativeSymbol **out, unsigned *n"
    )
    source = source.replace("return 1;", "*n = 1; return 0;")
    source = source.replace("(*fetch)(NativeSymbol **)", "(*fetch)(NativeSymbol **, unsigned *)")
    source = source.replace(
        "unsigned count = entries[index].fetch(&p);",
        "unsigned count; entries[index].fetch(&p, &count);",
    )
    rows, errors = providers([extract(tmp_path, REGISTRATION + source)])
    assert not errors and len(rows) == 2
    bad = source.replace("*n = 1;", "", 1)
    assert providers([extract(tmp_path, REGISTRATION + bad)])[1]
