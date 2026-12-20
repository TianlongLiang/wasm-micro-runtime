"""Check module scope and reviewed registration evidence on linked imports."""

import json

import pytest

from .cli_helpers import build_api, invoke

GUEST = """
__attribute__((import_module("env"),import_name("api"))) extern int raw(int);
int run(void) { return raw(1); }
"""
WRAPPER = "static int wrap(wasm_exec_env_t env, int value) { return value; }"


def prepare(tmp_path, setup, declarations="", wrapper=WRAPPER):
    build_api(tmp_path, GUEST, wrapper, "(i)i")
    source = tmp_path / "native.c"
    code = source.read_text().split("void install")[0] + declarations
    source.write_text(code + "\nvoid install(void) {\n" + setup + "\n}\n")
    return source


@pytest.mark.parametrize("forward", [False, True])
@pytest.mark.parametrize("intermediate", [False, True])
def test_unknown_helper_label_does_not_limit_provider_uncertainty(tmp_path, forward, intermediate):
    declarations = """
static NativeSymbol more[] = {{"api", wrap, "(i)i", 0}};
extern int load(const char *, NativeSymbol *, unsigned);
"""
    if forward:
        declarations += """
int load(const char *key, NativeSymbol *p, unsigned n) {
    return wasm_runtime_register_natives(key, p, n);
}
"""
    if intermediate:
        declarations += """
static int add(const char *key, NativeSymbol *p, unsigned n) { return load(key,p,n); }
"""
    helper = "add" if intermediate else "load"
    prepare(
        tmp_path,
        'wasm_runtime_register_natives("env",table,1);\n' + helper + '("label",more,1);',
        declarations,
    )
    report = invoke(tmp_path)
    (item,) = report["imports"]
    assert report["exit_code"] == (0 if forward else 2)
    assert item["provider_complete"] == forward
    assert item["status"] == ("verified" if forward else "unverified")
    if not forward:
        assert item["candidate_provider"]["table"] == "table"
        assert all(not finding.get("registration_module") for finding in report["findings"])


DYNAMIC = """
extern unsigned limit(void);
void use(void);
"""
CALL = 'wasm_runtime_register_natives("env", table, limit());'
RULE = dict(
    source="native.c", module="env", table="table", reason="The selected board uses all rows"
)


def reviewed(tmp_path, *rules, mode="check"):
    path = tmp_path / "review.json"
    path.write_text(json.dumps(rules))
    return invoke(tmp_path, mode, "--registration-statements", path)


@pytest.mark.parametrize("mode", ["check", "lint"])
def test_statement_binds_one_unresolved_site_and_marks_its_evidence(tmp_path, mode):
    prepare(tmp_path, CALL, DYNAMIC)
    assert invoke(tmp_path, mode)["exit_code"] == 2
    report = reviewed(tmp_path, RULE, mode=mode)
    assert report["exit_code"] == 0, report
    (entry,) = report["imports" if mode == "check" else "providers"]
    assert entry["status"] == "stated" and report["coverage"]["verified"] == 0
    assert report["coverage"]["stated"] == 1
    assert entry["registration_statement"]["reason"] == RULE["reason"]
    assert entry["registration_statement"]["count"] == 1
    if mode == "check":
        assert entry["provider_complete"] and report["stated_registrations"] == [
            entry["registration_statement"]
        ]


def test_statement_can_supply_the_module_for_a_reviewed_opaque_call(tmp_path):
    prepare(
        tmp_path, 'bind("log", table, 1);', "extern int bind(const char *,NativeSymbol *,unsigned);"
    )
    report = reviewed(tmp_path, RULE)
    assert report["exit_code"] == 0 and report["imports"][0]["status"] == "stated"


@pytest.mark.parametrize(
    "change",
    [
        {"source": "unrelated.c"},
        {"table": "other"},
        {"module": "other"},
        {"line": 1},
        {"count": 2},
        {"mode": "raw"},
        {"table_source": "other.c"},
    ],
)
def test_statement_cannot_change_known_operands_or_target_a_different_site(tmp_path, change):
    prepare(tmp_path, CALL, DYNAMIC)
    report = reviewed(tmp_path, dict(RULE, **change))
    assert report["exit_code"] == 2
    assert "REGISTRATION_UNUSED" in {f["code"] for f in report["findings"]}
    assert not report.get("stated_registrations")


@pytest.mark.parametrize(
    "change", [{"line": True}, {"reason": " "}, {"count": 0}, {"field": "api"}]
)
def test_invalid_statement_does_not_replace_proved_evidence(tmp_path, change):
    prepare(tmp_path, CALL.replace("limit()", "1"), DYNAMIC)
    report = reviewed(tmp_path, dict(RULE, **change))
    assert report["exit_code"] == 2
    assert report["imports"][0]["status"] == "verified"
    assert {f["code"] for f in report["findings"]} == {"REGISTRATION_INVALID"}


def test_statements_must_match_one_to_one(tmp_path):
    source = prepare(tmp_path, CALL + "\n" + CALL, DYNAMIC)
    report = reviewed(tmp_path, RULE)
    assert report["exit_code"] == 2 and not report.get("stated_registrations")
    lines = [n for n, line in enumerate(source.read_text().splitlines(), 1) if line == CALL]
    rules = [dict(RULE, line=line) for line in lines]
    report = reviewed(tmp_path, *rules)
    assert report["exit_code"] == 0 and len(report["stated_registrations"]) == 2
    report = reviewed(tmp_path, RULE, rules[0])
    assert report["exit_code"] == 2 and not report.get("stated_registrations")
    report = reviewed(tmp_path, rules[0], rules[0])
    assert report["exit_code"] == 2 and not report.get("stated_registrations")


def test_statement_cannot_override_mutated_rows(tmp_path):
    prepare(tmp_path, "table[0].func_ptr = 0;\n" + CALL, DYNAMIC)
    report = reviewed(tmp_path, RULE)
    assert report["exit_code"] == 2 and not report.get("stated_registrations")
    assert "TABLE_DYNAMIC" in {f["code"] for f in report["findings"]}


@pytest.mark.parametrize("resolved", [True, False])
def test_statement_never_suppresses_a_mismatch(tmp_path, resolved):
    prepare(
        tmp_path,
        CALL.replace("limit()", "1") if resolved else CALL,
        DYNAMIC,
        wrapper=WRAPPER.replace("int value", "long long value"),
    )
    report = reviewed(tmp_path, RULE)
    assert report["exit_code"] == 1 and report["imports"][0]["status"] == "mismatch"
    assert any(f["status"] == "mismatch" for f in report["findings"])
    assert any(f["code"] == "REGISTRATION_UNUSED" for f in report["findings"]) == resolved


def test_invalid_and_duplicate_reviews_do_not_assume_a_registration(tmp_path):
    prepare(tmp_path, CALL, DYNAMIC)
    path = tmp_path / "duplicate.json"
    path.write_text("[" + json.dumps(RULE)[:-1] + ', "count":1, "count":2}]')
    report = invoke(tmp_path, "check", "--registration-statements", path)
    assert report["exit_code"] == 2
    assert any(f["code"] == "REGISTRATION_INVALID" for f in report["findings"])
    assert not report.get("stated_registrations")


def test_stated_prefix_controls_only_the_reviewed_count(tmp_path):
    prepare(tmp_path, CALL, DYNAMIC)
    source = tmp_path / "native.c"
    source.write_text(
        source.read_text().replace(
            '{"api", wrap, "(i)i", 0}', '{"another", wrap, "(i)i", 0}, {"api", wrap, "(i)i", 0}'
        )
    )
    report = reviewed(tmp_path, dict(RULE, count=1))
    assert report["exit_code"] == 1
    assert [f["code"] for f in report["findings"]] == ["MISSING_PROVIDER"]
    complete = reviewed(tmp_path, RULE)
    assert complete["exit_code"] == 0
    assert complete["imports"][0]["registration_statement"]["count"] == 2


@pytest.mark.parametrize("bad_first", [True, False])
@pytest.mark.parametrize("same_layout", [True, False])
def test_each_stated_branch_is_measured(tmp_path, bad_first, same_layout):
    # A wrapper-only lint would accept both rows. The old branch differs
    # only in the layout measured for its private record.
    build_api(
        tmp_path,
        """
typedef struct { unsigned a, b; } Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned);
int send(Packet *p) { return raw((unsigned)p); }
int run(void) { Packet p = {1, 2}; return send(&p); }
""",
        """
typedef struct { unsigned a, b; } Packet;
int wrap(wasm_exec_env_t env, Packet *p) { return p->b; }
""",
        "(*)i",
    )
    site = tmp_path / "native.c"
    current = 'wasm_runtime_register_natives("env",table,1);'
    other = 'wasm_runtime_register_natives("env",more,1);'
    first, second = (other, current) if bad_first else (current, other)
    site.write_text(
        site.read_text().split("void install")[0]
        + """
extern int board(void);
typedef struct { unsigned a; VALUE b; } Legacy;
static int older(wasm_exec_env_t env, Legacy *p) { return p->b; }
static NativeSymbol more[] = {{"api", older, "(*)i", 0}};
""".replace("VALUE", "unsigned" if same_layout else "unsigned long long")
        + f"void install(void) {{ if (board()) {{ {first} }} else {{ {second} }} }}"
    )
    rules = (RULE, dict(RULE, table="more"))
    report = reviewed(tmp_path, *rules)
    (entry,) = report["imports"]
    assert report["exit_code"] == (0 if same_layout else 1), report
    assert entry["status"] == ("stated" if same_layout else "mismatch")
    assert {p["wrapper"] for p in entry["alternatives"]} == {"older", "wrap"}
    assert entry["call_abi"] == "verified"
    assert entry["shared_memory"] == ("verified" if same_layout else "mismatch")
    assert {p["wrapper"]: p["shared_memory"] for p in entry["alternatives"]} == {
        "older": "verified" if same_layout else "mismatch",
        "wrap": "verified",
    }
    assert report["coverage"]["native_records_probed"] == 2
    assert all(p["records"] for p in entry["alternatives"])
    if not same_layout:
        assert any(
            f["status"] == "mismatch" and f["alternative_table"] == "more"
            for f in report["findings"]
        )
    incomplete = reviewed(tmp_path, RULE)
    assert incomplete["exit_code"] == 2
    assert not incomplete["imports"][0]["provider_complete"]
    assert incomplete["imports"][0]["call_abi"] == "unverified"
    assert incomplete["imports"][0]["shared_memory"] == "unverified"


def test_stated_alternative_without_the_import_is_not_a_pass(tmp_path):
    prepare(
        tmp_path,
        'if (board()) wasm_runtime_register_natives("env",table,1);'
        ' else wasm_runtime_register_natives("env",more,1);',
        'extern int board(void); static NativeSymbol more[] = {{"different",wrap,"(i)i",0}};',
    )
    report = reviewed(tmp_path, RULE, dict(RULE, table="more"))
    assert report["exit_code"] == 2
    assert report["imports"][0]["status"] == "unverified"


def test_stated_unconditional_registrations_keep_precedence(tmp_path):
    prepare(
        tmp_path,
        'wasm_runtime_register_natives("env",more,limit());' + CALL,
        DYNAMIC + 'static NativeSymbol more[] = {{"api",wrap,"(I)i",0}};',
    )
    report = reviewed(tmp_path, RULE, dict(RULE, table="more"))
    assert report["exit_code"] == 0 and report["imports"][0]["status"] == "stated"
    assert "alternatives" not in report["imports"][0]


def test_two_calls_in_same_branch_do_not_prove_both_are_visible(tmp_path):
    prepare(
        tmp_path,
        'if (board()) { wasm_runtime_register_natives("env",more,1);'
        ' wasm_runtime_register_natives("env",table,1); }',
        'extern int board(void); static NativeSymbol more[] = {{"api",wrap,"(I)i",0}};',
    )
    report = reviewed(tmp_path, RULE, dict(RULE, table="more"))
    assert report["exit_code"] == 2
    assert report["imports"][0]["status"] == "unverified"
    assert not any(f["status"] == "mismatch" for f in report["findings"])
