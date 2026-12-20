"""Each reviewed module must match a real registration with preserved operands."""

import pytest

from .test_registration_reviews import RULE, prepare, reviewed

MORE = dict(RULE, table="more", module="status")
TABLES = """
static NativeSymbol more[] = {{"read",wrap,"(i)i",0}};
extern int board(void);
"""
GETTERS = """
static unsigned entries(NativeSymbol **out) { *out=table; return 1; }
static unsigned others(NativeSymbol **out) { *out=more; return 1; }
static const struct { const char *name; unsigned (*get)(NativeSymbol **); } list[] = {
    {"env",entries}, {"status",others}
};
"""
LOOP = """
NativeSymbol *p;
unsigned k=2;
while (k) {
    k--;
    unsigned n=list[k].get(&p);
    if (!wasm_runtime_register_natives(list[k].name,p,n)) return;
}
"""


@pytest.mark.parametrize("reverse", [False, True])
def test_distinct_reviewed_modules_share_a_loop_call(tmp_path, reverse):
    setup = LOOP.replace("while (k)", "for (; k;)") if reverse else LOOP
    prepare(tmp_path, setup, TABLES + GETTERS)
    assert reviewed(tmp_path, mode="lint")["exit_code"] == 2
    report = reviewed(tmp_path, MORE, RULE, mode="lint")
    assert report["exit_code"] == 0, report
    assert {(p["module"], p["table"], p["status"]) for p in report["providers"]} == {
        ("env", "table", "stated"),
        ("status", "more", "stated"),
    }


@pytest.mark.parametrize(
    "rules",
    [
        (RULE,),
        (RULE, RULE),
        (RULE, dict(MORE, table="table")),
        (MORE, dict(RULE, module="other")),
        (RULE, MORE, MORE),
    ],
)
def test_loop_review_cannot_omit_duplicate_or_rebind_rows(tmp_path, rules):
    prepare(tmp_path, LOOP, TABLES + GETTERS)
    report = reviewed(tmp_path, *rules, mode="lint")
    assert report["exit_code"] == 2, report


HELPER = """
static int add(const char *name, NativeSymbol *p, unsigned n) {
    if (!board()) return 0;
    return wasm_runtime_register_natives(name,p,n);
}
"""
SITES = """
if (!add("env",table,1)) return;
add("status",more,1);
"""


@pytest.mark.parametrize("site", ["inside", "outside", "unspecified"])
def test_review_can_name_the_definition_or_its_invocation(tmp_path, site):
    source = prepare(tmp_path, SITES, TABLES + HELPER)
    assert reviewed(tmp_path)["exit_code"] == 2
    lines = source.read_text().splitlines()

    def rule(entry):
        if site == "unspecified":
            return entry
        token = "return wasm_runtime" if site == "inside" else f'add("{entry["module"]}"'
        return dict(entry, line=next(i for i, line in enumerate(lines, 1) if token in line))

    report = reviewed(tmp_path, rule(MORE), rule(RULE))
    assert report["exit_code"] == 0 and report["imports"][0]["status"] == "stated", report
    assert len(report["stated_registrations"]) == 2


@pytest.mark.parametrize("edit", ["p[0].symbol=0;", "n--;", "name=0;", "save(p);"])
def test_review_cannot_restore_changed_or_escaped_helper_operands(tmp_path, edit):
    body = HELPER.replace("if (!board())", edit + " if (!board())")
    prepare(tmp_path, SITES, TABLES + "extern void save(NativeSymbol*);" + body)
    assert reviewed(tmp_path, RULE, MORE)["exit_code"] == 2


def test_missing_helper_review_is_still_a_gap(tmp_path):
    prepare(tmp_path, SITES, TABLES + HELPER)
    report = reviewed(tmp_path, RULE)
    assert report["exit_code"] == 2
    assert any(f.get("registration_module") == "status" for f in report["findings"])


def test_fresh_unconditional_getter_supersedes_an_earlier_optional_assignment(tmp_path):
    prepare(
        tmp_path,
        """
        NativeSymbol *p;
        unsigned count;
        if (board()) count=others(&p);
        count=entries(&p);
        wasm_runtime_register_natives("env",p,count);
        """,
        TABLES + GETTERS,
    )
    report = reviewed(tmp_path)
    assert report["exit_code"] == 0, report
    assert report["imports"][0]["status"] == "verified"


@pytest.mark.parametrize(
    "earlier,fresh",
    [
        ("", "if (board()) count=entries(&p);"),
        ("", "count=entries(&q);"),
        ("unsigned *saved=&count;", "count=entries(&p); *saved=9;"),
        ("NativeSymbol **saved=&p;", "count=entries(&p); *saved=more;"),
    ],
)
def test_fresh_getter_must_replace_both_unescaped_slots(tmp_path, earlier, fresh):
    prepare(
        tmp_path,
        f"""
        NativeSymbol *p, *q;
        unsigned count;
        {earlier}
        if (board()) count=others(&p);
        {fresh}
        wasm_runtime_register_natives("env",p,count);
        """,
        TABLES + GETTERS,
    )
    report = reviewed(tmp_path)
    assert report["exit_code"] == 2, report


def test_reviewed_unknown_count_includes_terminator_unless_bounded(tmp_path):
    from .test_registration_reviews import CALL, DYNAMIC

    source = prepare(tmp_path, CALL, DYNAMIC)
    source.write_text(
        source.read_text().replace('{"api", wrap, "(i)i", 0}', '{"api", wrap, "(i)i", 0}, {0}')
    )
    report = reviewed(tmp_path, RULE)
    assert report["exit_code"] == 2
    assert any(f["code"] == "PROVIDER_ROW" for f in report["findings"])
    bounded = reviewed(tmp_path, dict(RULE, count=1))
    assert bounded["exit_code"] == 0 and bounded["imports"][0]["status"] == "stated"
