"""Resolve immutable module tables while retaining dynamic-loop failures."""

import pytest

from utils.checks.bindings import providers

from ..ast_helpers import extract

SOURCE = """
typedef struct NativeSymbol { const char *symbol; void *func_ptr;
 const char *signature; void *attachment; } NativeSymbol;
static int impl(void *env) { return 1; }
static NativeSymbol symbols[] = {{"api", impl, "()i", 0}};
unsigned getter(NativeSymbol **out) { *out=symbols; return 1; }
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static const struct Module { const char *name; unsigned (*get)(NativeSymbol **); }
 modules[] = {{"first", getter}, {"second", getter}};
int register_all(void) {
 for (unsigned i=0; i<sizeof(modules)/sizeof(modules[0]); i++) {
  const char *name=modules[i].name;
  NativeSymbol *table;
  unsigned count=modules[i].get(&table);
  if (!wasm_runtime_register_natives(name, table, count)) return 0;
 }
 return 1;
}
"""


def test_static_module_getter_table_registers_in_order(tmp_path):
    unit = extract(tmp_path, SOURCE)
    rows, errors = providers([unit])
    assert not errors, errors
    assert [(r["module"], r["field"]) for r in rows] == [("first", "api"), ("second", "api")]


@pytest.mark.parametrize(
    "old,new",
    [
        ("static const struct Module", "static struct Module"),
        ("unsigned i=0;", "unsigned i=1;"),
        ("unsigned count=modules", "unsigned char count=modules"),
        ("i<sizeof(modules)/sizeof(modules[0])", "i<sizeof(modules)/sizeof(modules[0]) && 1"),
        ("; i++)", "; i+=2)"),
        ("i<sizeof(modules)/sizeof(modules[0])", "i<1"),
        (" for (unsigned i=", " if (symbols[0].attachment)\n for (unsigned i="),
        ("  const char *name=", "  if (i) continue;\n  const char *name="),
        ("  const char *name=", "  if (i) return 1;\n  const char *name="),
        ("  unsigned count=", "  i++;\n  unsigned count="),
        ("modules[i].get(&table)", "modules[0].get(&table)"),
        ("table, count)", "table, count+1)"),
        ("table, count)", "table, -count)"),
        ("table, count)", "table, (unsigned char)count)"),
        ("modules[i].get(&table)", "modules[(unsigned char)i].get(&table)"),
        ("unsigned count=modules", "unsigned count=(unsigned char)modules"),
        ("i<sizeof(modules)", "-i<sizeof(modules)"),
        ("modules[i].get(&table)", "modules[i++].get(&table)"),
        (
            "  if (!wasm_runtime_register_natives",
            "  if (count)\n  if (!wasm_runtime_register_natives",
        ),
    ],
)
def test_unsupported_table_loop_stays_unverified(tmp_path, old, new):
    assert old in SOURCE
    text = SOURCE.replace(old, new)
    if old == "static const struct Module":
        text += "\nvoid alter(void) { modules[0].get = 0; }"
    rows, errors = providers([extract(tmp_path, text)])
    assert errors
    assert not rows


REAL = (
    SOURCE[: SOURCE.index("int register_all")]
    + """
enum { FIRST, SECOND, MOD_NUM };
extern void log_error(const char *);
extern void cleanup(void);
int register_all(void) {
 NativeSymbol *table;
 unsigned count;
 for (unsigned i=0; i<MOD_NUM; i++) {
  const char *name=modules[i].name;
  count=modules[i].get(&table);
  if (count && !wasm_runtime_register_natives(name, table, count)) {
   log_error(name);
   goto fail;
  }
 }
 return 1;
fail:
 cleanup();
 return 0;
}
"""
)


@pytest.mark.parametrize("guard", ["count", "count > 0", "count != 0"])
@pytest.mark.parametrize("exit", ["goto fail;", "return 0;", "break;"])
def test_assigned_getter_count_and_failure_exit(tmp_path, guard, exit):
    unit = extract(tmp_path, REAL.replace("count &&", guard + " &&").replace("goto fail;", exit))
    rows, errors = providers([unit])
    assert not errors, errors
    assert [(r["module"], r["field"]) for r in rows] == [("first", "api"), ("second", "api")]
    assert not any(c.get("count_needs_layout") for c in unit["registration_calls"])


@pytest.mark.parametrize(
    "old,new",
    [
        ("count=modules", "count=1; count=modules"),
        ("name, table, count)", "name, table, count+1)"),
        ("count=modules[i].get(&table);", "count=modules[i].get(&table); table++;"),
        ("count=modules[i].get(&table);", "count=modules[i].get(&table); count++;"),
        ("log_error(name);", "log_error(name); count++;"),
        ("unsigned i=0", "unsigned char i=0"),
        ("i<MOD_NUM", "i<MOD_NUM-1"),
        ("const struct Module", "struct Module"),
        ('{"second", getter}', '{"second", 0}'),
    ],
)
def test_real_loop_near_misses_stay_unverified(tmp_path, old, new):
    text = REAL.replace(old, new)
    if old == "const struct Module":
        text += "\nvoid alter(void) { modules[0].get = 0; }"
    unit = extract(tmp_path, text)
    rows, errors = providers([unit])
    assert errors and not rows


@pytest.mark.parametrize(
    "bound,portable",
    [
        ("MOD_NUM", True),
        ("(MOD_NUM + 0)", True),
        ("sizeof(modules)/sizeof(modules[0])", True),
        ("ARRAY_SIZE(modules)", True),
        ("MODEL_COUNT", False),
    ],
)
def test_enum_and_array_size_portability(tmp_path, bound, portable):
    prelude = """
#define ARRAY_SIZE(a) (sizeof(a)/sizeof((a)[0]) + 0 * sizeof(char[1 - 2 * !!__builtin_types_compatible_p(__typeof__(a), __typeof__(&(a)[0]))]))
struct Model {char x; long long y;};
enum { MODEL_COUNT = sizeof(struct Model) == 16 ? MOD_NUM : 1 };
"""
    text = REAL.replace("int register_all", prelude + "int register_all").replace(
        "i<MOD_NUM", "i<" + bound
    )
    unit = extract(tmp_path, text)
    assert len(unit["registration_calls"]) == 2, unit["registration_calls"]
    assert all(bool(c.get("count_needs_layout")) != portable for c in unit["registration_calls"])


@pytest.mark.parametrize(
    "change",
    [
        "enum { MOD_NUM = sizeof(struct Model) == 16 ? 2 : 1 };",
        "enum { MODEL_BASE = sizeof(struct Model) == 16 ? 1 : 0, MOD_NUM };",
        "enum { MODEL_BASE = _Alignof(struct Model), MOD_NUM = MODEL_BASE == 8 ? 2 : 1 };",
        "enum { MODEL_BASE = __builtin_offsetof(struct Model, y), MOD_NUM = MODEL_BASE == 8 ? 2 : 1 };",
    ],
)
def test_layout_dependent_enum_initializer_chain_stays_flagged(tmp_path, change):
    text = REAL.replace(
        "enum { FIRST, SECOND, MOD_NUM };", "struct Model {char x; long long y;}; " + change
    )
    unit = extract(tmp_path, text)
    assert all(c.get("count_needs_layout") for c in unit["registration_calls"])
    assert len(unit["registration_calls"]) == 2


@pytest.mark.parametrize("statement", ["i++;", "table++;", "count++;", "name++;"])
def test_mutated_registration_operands_are_rejected(tmp_path, statement):
    text = REAL.replace("if (count &&", statement + " if (count &&")
    rows, errors = providers([extract(tmp_path, text)])
    assert errors and not rows


def test_designated_module_table_surrounded_by_initialization_and_cleanup(tmp_path):
    text = REAL.replace(
        "static const struct Module",
        "enum { FIRST, SECOND, MOD_NUM };\nextern int initialize(void *);\nstatic const struct Module",
    )
    text = text.replace("modules[] =", "modules[MOD_NUM] =")
    text = text.replace(
        'modules[MOD_NUM] = {{"first", getter}, {"second", getter}};',
        'modules[MOD_NUM] = {[FIRST]={"first", getter}, [SECOND]={"second", getter}};',
    )
    # Remove only the original enum after the table.
    text = text.replace("\nenum { FIRST, SECOND, MOD_NUM };\nextern void", "\nextern void")
    text = text.replace(" for (unsigned i=0;", " initialize(0);\n for (unsigned i=0;")
    skipped = text.replace(" initialize(0);", " if (!initialize(0)) return 0;")
    assert not providers([extract(tmp_path, skipped)])[0]
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors, errors
    assert [(r["module"], r["field"]) for r in rows] == [("first", "api"), ("second", "api")]


def test_count_and_name_assignments_use_last_loop_iteration_values(tmp_path):
    text = REAL.replace(
        " NativeSymbol *table;\n unsigned count;",
        " NativeSymbol *table;\n unsigned count; const char *name;",
    )
    text = text.replace("  const char *name=", "  name=")
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors
    assert len(rows) == 2


@pytest.mark.parametrize(
    "old,new",
    [
        ("log_error(name);", "do { if (count) log_error(name); } while (0);"),
        ("log_error(name);", 'log_error("failed");'),
        ("goto fail;", "return -1;"),
        ("goto fail;", "return;"),
        ("for (unsigned i=0;", "unsigned i; for (i=0;"),
        ("name, table, count)", "modules[i].name, table, count)"),
        (" NativeSymbol *table;", " NativeSymbol *table = 0;"),
        ("unsigned count;", "__SIZE_TYPE__ count;"),
        (
            "!wasm_runtime_register_natives(name, table, count)",
            "wasm_runtime_register_natives(name, table, count) == 0",
        ),
        ("i<MOD_NUM", "i!=MOD_NUM"),
    ],
)
def test_equivalent_registration_loop_forms(tmp_path, old, new):
    text = REAL.replace(old, new)
    if new == "return;":
        text = (
            text.replace("int register_all", "void register_all")
            .replace(" }\n return 1;", " }\n return;")
            .replace(" cleanup();\n return 0;", " cleanup();\n return;")
        )
    if new == "modules[i].name, table, count)":
        text = text.replace("  const char *name=modules[i].name;\n", "").replace(
            "log_error(name);", "log_error(modules[i].name);"
        )
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors, errors
    assert len(rows) == 2


@pytest.mark.parametrize(
    "statement",
    [
        "count++;",
        "table++;",
        "name++;",
        "i++;",
        "goto retry;",
        "retry: log_error(name);",
        'wasm_runtime_register_natives("other", symbols, 1);',
        'do { wasm_runtime_register_natives("other", symbols, 1); } while(0);',
        "log_error((const char *)&count);",
    ],
)
def test_failure_branch_side_effects_stay_unverified(tmp_path, statement):
    text = REAL.replace("log_error(name);", statement)
    if statement == "goto retry;":
        text = text.replace("  const char *name=", "retry:; const char *name=")
    rows, errors = providers([extract(tmp_path, text)])
    assert errors and not rows


def test_direct_table_rows_and_forwarder_in_loop(tmp_path):
    text = REAL.replace("unsigned (*get)(NativeSymbol **);", "NativeSymbol *table; unsigned count;")
    text = text.replace(
        '{"first", getter}, {"second", getter}', '{"first", symbols, 1}, {"second", symbols, 1}'
    )
    text = text.replace(
        "count=modules[i].get(&table);", "table=modules[i].table; count=modules[i].count;"
    )
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors, errors
    assert len(rows) == 2
    text = text.replace(
        "extern void cleanup(void);",
        "extern void cleanup(void);\n"
        "int forward(const char *n, NativeSymbol *t, unsigned c) "
        "{ return wasm_runtime_register_natives(n,t,c); }",
    )
    text = text.replace(
        "!wasm_runtime_register_natives(name, table, count)", "!forward(name, table, count)"
    )
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors, errors
    assert len(rows) == 2


@pytest.mark.parametrize(
    "change",
    [
        "table=modules[0].table; count=modules[i].count;",
        "table=modules[i].table; count=modules[0].count;",
        "table=modules[i].table; count=modules[i].count; table++;",
    ],
)
def test_direct_table_rows_require_same_index(tmp_path, change):
    text = REAL.replace("unsigned (*get)(NativeSymbol **);", "NativeSymbol *table; unsigned count;")
    text = text.replace(
        '{"first", getter}, {"second", getter}', '{"first", symbols, 1}, {"second", symbols, 1}'
    )
    text = text.replace("count=modules[i].get(&table);", change)
    rows, errors = providers([extract(tmp_path, text)])
    assert errors and not rows


def test_failure_branch_helper_cannot_register_another_module(tmp_path):
    text = REAL.replace(
        "extern void cleanup(void);",
        "extern void cleanup(void);\nstatic void extra(void) "
        '{ wasm_runtime_register_natives("other", symbols, 1); }',
    )
    rows, errors = providers([extract(tmp_path, text.replace("log_error(name);", "extra();"))])
    assert errors
    assert not any(row["module"] in ("first", "second") for row in rows)


def test_direct_rows_without_loop_locals(tmp_path):
    text = SOURCE.replace(
        "unsigned (*get)(NativeSymbol **);", "NativeSymbol *table; unsigned count;"
    )
    text = text.replace(
        '{"first", getter}, {"second", getter}', '{"first", symbols, 1}, {"second", symbols, 1}'
    )
    text = (
        text[: text.index("  const char *name=")]
        + """
  if (wasm_runtime_register_natives(modules[i].name, modules[i].table,
                                   modules[i].count) == 0) return -1;
 }
 return 1;
}
"""
    )
    rows, errors = providers([extract(tmp_path, text)])
    assert not errors and [row["module"] for row in rows] == ["first", "second"]
    for bad in ("modules[0].count", "(unsigned char)modules[i].count"):
        rows, errors = providers([extract(tmp_path, text.replace("modules[i].count", bad))])
        assert errors and not rows


def test_failure_helper_in_another_unit_cannot_register(tmp_path):
    text = REAL.replace(
        "extern void cleanup(void);", "extern void cleanup(void); extern void failure_log(void);"
    )
    text = text.replace("log_error(name);", "failure_log();")
    caller_unit = extract(tmp_path, text)
    other = tmp_path / "other"
    other.mkdir()
    prefix = SOURCE[: SOURCE.index("static const struct Module")]
    helper_unit = extract(
        other,
        prefix
        + """
    static void nested(void) { wasm_runtime_register_natives("extra",symbols,1); }
    void failure_log(void) { nested(); }
    """,
    )
    rows, errors = providers([caller_unit, helper_unit])
    assert errors
    assert not any(row["module"] in ("first", "second") for row in rows)


def test_failure_helper_cycles_terminate_without_registration(tmp_path):
    text = REAL.replace(
        "extern void cleanup(void);", "extern void cleanup(void); extern void failure_log(void);"
    )
    text = text.replace("log_error(name);", "failure_log();")
    caller_unit = extract(tmp_path, text)
    other = tmp_path / "other"
    other.mkdir()
    helper_unit = extract(
        other,
        """
    void failure_log(void);
    static void nested(void) { failure_log(); }
    void failure_log(void) { nested(); }
    """,
    )
    rows, errors = providers([caller_unit, helper_unit])
    assert not errors
    assert len(rows) == 2


@pytest.mark.parametrize(
    "declaration,return_value,portable",
    [
        ("unsigned n=sizeof(symbols)/sizeof(symbols[0]);", "n", True),
        ("unsigned n; n=sizeof(symbols)/sizeof(symbols[0]);", "n", True),
        ("unsigned n=1; n=1;", "n", False),
        ("unsigned n=1; n++;", "n", False),
        ("unsigned n=1; unsigned *p=&n;", "n", False),
        ("unsigned n=sizeof(long);", "n", False),
        ("unsigned n=__builtin_choose_expr(sizeof(long)==8,1,2);", "n", False),
        ("unsigned n=_Generic((long)0,long:sizeof(long),default:1);", "n", False),
    ],
)
def test_getter_local_count_requires_one_portable_assignment(
    tmp_path, declaration, return_value, portable
):
    text = SOURCE.replace(
        "*out=symbols; return 1;", declaration + " *out=symbols; return " + return_value + ";"
    )
    unit = extract(tmp_path, text)
    assert bool(unit["getters"][0].get("count_needs_layout")) != portable


def test_array_length_derived_from_layout_is_not_portable(tmp_path):
    text = SOURCE.replace(
        'symbols[] = {{"api", impl, "()i", 0}}', 'symbols[sizeof(long)] = {{"api", impl, "()i", 0}}'
    )
    text = text.replace(
        "*out=symbols; return 1;", "*out=symbols; return sizeof(symbols)/sizeof(symbols[0]);"
    )
    unit = extract(tmp_path, text)
    assert unit["getters"][0].get("count_needs_layout")


@pytest.mark.parametrize(
    "declaration,result,expected",
    [
        ("", "(_Bool)2", 1),
        ("_Bool n=2;", "n", 1),
        ("unsigned char n=256;", "n", 0),
        ("unsigned n=2;", "(_Bool)n", 1),
    ],
)
def test_getter_count_conversions_keep_their_value(tmp_path, declaration, result, expected):
    text = SOURCE.replace(
        "*out=symbols; return 1;", declaration + " *out=symbols; return " + result + ";"
    )
    unit = extract(tmp_path, text)
    assert unit["getters"][0]["count"] == expected


@pytest.mark.parametrize("terms", [1, 128, 256])
@pytest.mark.parametrize("first,safe", [("0", True), ("i++", False)])
def test_expanded_format_checks_visit_even_the_deepest_operand(tmp_path, terms, first, safe):
    # A left-deep sum with a realistic expanded length (over 60k at 256 terms).
    prefix = """
#define AT(fmt, i) ((sizeof(fmt) > (i)+1 && (fmt)[i] == '%' && (fmt)[(i)+1] == 'p') ? 1 : 0)
"""
    checks = " + ".join(
        f'AT("unable to register native module %s, check the module configuration", {i})'
        for i in range(terms)
    )
    macro = f"""
#define LOG(name) do {{ int ok = ({first} + {checks}) == 0; if (ok) log_error(name); }} while (0)
"""
    source = prefix + macro + REAL.replace("log_error(name);", "LOG(name);")
    rows, errors = providers([extract(tmp_path, source)])
    assert len(rows) == (2 if safe else 0)
    assert bool(errors) != safe


def test_deep_expression_cannot_hide_a_registration_guard(tmp_path):
    call = 'wasm_runtime_register_natives("port", symbols, 1)'
    body = "if (enabled) (void)(" + call + " + 0" * 120 + ");"
    source = SOURCE.split("int register_all")[0] + "void start(int enabled) {" + body + "}"
    rows, errors = providers([extract(tmp_path, source)])
    assert not rows and errors[0]["code"] == "PROVIDER_DYNAMIC"
