"""Library searches read a table but return a potentially writable row."""

import pytest

from utils.checks.bindings import providers

from ..ast_helpers import REGISTRATION, extract

SEARCH = """
extern void *bsearch(const void *, const void *, __SIZE_TYPE__, __SIZE_TYPE__,
                     int (*)(const void *, const void *));
static int compare(const void *a, const void *b) {
    return ((const NativeSymbol *)a)->symbol != ((const NativeSymbol *)b)->symbol;
}
static unsigned fetch(NativeSymbol **out) { *out = table; return 1; }
void setup(void) {
    NativeSymbol key = {0};
    NativeSymbol *p;
    unsigned n = fetch(&p);
    NativeSymbol *row = SEARCH;
    USE
    wasm_runtime_register_natives("port", table, 1);
}
"""


@pytest.mark.parametrize("base", ["table", "p"])
@pytest.mark.parametrize(
    "use,valid",
    [
        ("if (row) (void)row->signature;", True),
        ("if (row) row->func_ptr = 0;", False),
        ("void *alias = row; ((NativeSymbol *)alias)->symbol = 0;", False),
        ("((NativeSymbol *)SEARCH)->attachment = 0;", False),
        ("extern void save(void *); save(row);", False),
    ],
)
def test_search_result_aliases_only_the_element_not_a_known_prefix(tmp_path, base, use, valid):
    search = f"bsearch(&key, {base}, n, sizeof(*p), compare)"
    text = SEARCH.replace("USE", use).replace("SEARCH", search)
    rows, errors = providers([extract(tmp_path, REGISTRATION + text)])
    assert bool(rows) == valid and bool(errors) != valid
    if not valid:
        assert "TABLE_DYNAMIC" in {error["code"] for error in errors}


@pytest.mark.parametrize("name", ["custom_search", "bsearch"])
def test_unknown_search_or_nonstandard_prototype_is_not_a_reader(tmp_path, name):
    text = f"""
    extern void *{name}(void *, NativeSymbol *, unsigned, unsigned, int);
    void setup(void) {{
        {name}(0, table, 1, sizeof(*table), 0);
        wasm_runtime_register_natives("port", table, 1);
    }}
    """
    rows, errors = providers([extract(tmp_path, REGISTRATION + text)])
    assert errors and not rows


def test_search_result_does_not_designate_the_first_row(tmp_path):
    code = SEARCH.replace("SEARCH", "bsearch(&key, p, n, sizeof(*p), compare)")
    code = code.replace("USE", "").replace('"port", table, 1', '"port", row, 1')
    rows, errors = providers([extract(tmp_path, REGISTRATION + code)])
    assert not rows and errors


def test_rebinding_search_base_does_not_hide_a_later_write(tmp_path):
    code = SEARCH.replace("SEARCH", "bsearch(&key, p, n, sizeof(*p), compare)")
    code = code.replace("USE", "p = 0; if (row) row->symbol = 0;")
    rows, errors = providers([extract(tmp_path, REGISTRATION + code)])
    assert not rows and any(f["code"] == "TABLE_DYNAMIC" for f in errors)
