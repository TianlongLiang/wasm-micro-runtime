"""Setup proofs keep the success path complete across ordinary C forms."""

import pytest

from utils.checks.bindings import providers

from ..ast_helpers import REGISTRATION, extract
from .test_table_registration import SOURCE


@pytest.mark.parametrize(
    "returns,exit,valid",
    [
        ("void *", "return 0;", True),
        ("void *", "return (void *)1;", False),
        ("void", "return;", True),
    ],
)
def test_setup_failure_results(tmp_path, returns, exit, valid):
    code = REGISTRATION + f"""
extern int wasm_runtime_init(void);
{returns} setup(void) {{
    if (!wasm_runtime_init()) {{ {exit} }}
    wasm_runtime_register_natives("svc", table, 1);
    {"return 0;" if returns != "void" else ""}
}}
"""
    rows, issues = providers([extract(tmp_path, code)])
    assert bool(rows) == valid and bool(issues) != valid


@pytest.mark.parametrize(
    "change,valid",
    [
        ("", True),
        ("early", False),
        ("external", False),
        ("no_failure", False),
    ],
)
def test_integer_repeat_guard_needs_failure_exits_and_a_later_set(tmp_path, change, valid):
    code = REGISTRATION + """
static _Bool ready;
int setup(void) {
    if (ready) return 0;
    if (!wasm_runtime_register_natives("svc", table, 1)) return -5;
    ready = 1;
    return 0;
}
"""
    if change == "early":
        code = code.replace("if (!wasm_", "ready = 1; if (!wasm_").replace("    ready = 1;", "")
    elif change == "external":
        code += "void reset(void) { ready = 0; }"
    elif change == "no_failure":
        code = code.replace("return -5;", "return 0;")
    rows, issues = providers([extract(tmp_path, code)])
    assert bool(rows) == valid and bool(issues) != valid


@pytest.mark.parametrize(
    "change,valid",
    [
        ("", True),
        ("early", False),
        ("escaped", False),
        ("different_result", False),
    ],
)
def test_common_exit_result_is_false_on_each_forward_jump(tmp_path, change, valid):
    code = REGISTRATION + """
extern _Bool start_board(void);
extern void note(int);
extern void change(void *);
_Bool setup(void) {
    _Bool result = 0;
    if (!start_board()) goto done;
    if (!wasm_runtime_register_natives("svc", table, 1)) goto done;
    result = 1;
done:
    note(result);
    return result;
}
"""
    if change == "early":
        code = code.replace("if (!start_board())", "result=1; if (!start_board())").replace(
            "    result = 1;", ""
        )
    elif change == "escaped":
        code = code.replace("if (!start_board())", "change(&result); if (!start_board())")
    elif change == "different_result":
        code = code.replace("return result;", "return 1;")
    rows, issues = providers([extract(tmp_path, code)])
    assert bool(rows) == valid and bool(issues) != valid


@pytest.mark.parametrize(
    "change,valid",
    [
        ("", True),
        ("wrong_guard", False),
        ("unconditional_success", False),
        ("set_flag", False),
        ("escape_flag", False),
    ],
)
def test_guarded_steps_require_the_previous_result(tmp_path, change, valid):
    code = REGISTRATION + """
extern _Bool start_board(void);
extern void change(void *);
_Bool setup(int enabled) {
    _Bool passed = start_board();
    if (passed) {
        passed = wasm_runtime_register_natives("svc", table, 1);
    }
    if (passed) {
        passed = wasm_runtime_register_natives("status", table, 1);
    }
    return passed;
}
"""
    if change == "wrong_guard":
        code = code.replace("if (passed)", "if (enabled)", 1)
    elif change == "unconditional_success":
        code = code.replace("return passed;", "return 1;")
    elif change == "set_flag":
        code = code.replace("    return passed;", "    passed=1; return passed;")
    elif change == "escape_flag":
        code = code.replace("    return passed;", "    change(&passed); return passed;")
    rows, issues = providers([extract(tmp_path, code)])
    assert (len(rows) == 2) == valid
    assert bool(issues) != valid


@pytest.mark.parametrize(
    "edit,valid",
    [
        ("", True),
        ("reassign", False),
        ("wrong_test", False),
        ("escape", False),
    ],
)
def test_loop_local_result_must_test_the_only_assignment(tmp_path, edit, valid):
    code = SOURCE.replace(
        "if (!wasm_runtime_register_natives(name, table, count)) return 0;",
        "_Bool result; result=wasm_runtime_register_natives(name, table, count); if (!result) return 0;",
    )
    if edit == "reassign":
        code = code.replace("if (!result)", "result=1; if (!result)")
    elif edit == "wrong_test":
        code = code.replace("if (!result)", "if (!count)")
    elif edit == "escape":
        code = "extern void save(void *);\n" + code.replace(
            "if (!result)", "save(&result); if (!result)"
        )
    rows, issues = providers([extract(tmp_path, code)])
    assert bool(rows) == valid and bool(issues) != valid


@pytest.mark.parametrize(
    "mutation,valid",
    [
        ("", True),
        ("void alter(void) { modules[0].name=0; }", False),
        ("extern void save(void *); void alter(void) { save(modules); }", False),
    ],
)
def test_private_rows_need_all_selected_uses_to_be_reads(tmp_path, mutation, valid):
    code = SOURCE.replace("static const struct Module", "static struct Module") + mutation
    rows, issues = providers([extract(tmp_path, code)])
    assert bool(rows) == valid and bool(issues) != valid


@pytest.mark.parametrize(
    "guard,valid",
    [
        ("if (!modules[i].get) continue;", True),
        ("if (!modules[i].get) { continue; }", True),
        ("", False),
        ("if (!modules[0].get) continue;", False),
        ("if (!modules[i].name) continue;", False),
    ],
)
def test_null_row_skip_requires_its_own_getter(tmp_path, guard, valid):
    code = SOURCE.replace(
        '{"first", getter}, {"second", getter}',
        '{"first", getter}, {"second", getter}, {"empty", 0}',
    ).replace("  const char *name=", guard + " const char *name=")
    rows, issues = providers([extract(tmp_path, code)])
    assert (len(rows) == 2) == valid
    assert bool(issues) != valid


@pytest.mark.parametrize(
    "change,valid",
    [
        ("", True),
        ("outside", False),
        ("escape", False),
        ("conditional", False),
    ],
)
def test_static_initializer_with_symbols_has_one_selected_owner(tmp_path, change, valid):
    code = REGISTRATION + """
typedef struct {
    const char *native_module_name;
    NativeSymbol *native_symbols;
    unsigned n_native_symbols;
} RuntimeInitArgs;
extern int wasm_runtime_full_init(RuntimeInitArgs *);
extern void save(void *);
static RuntimeInitArgs settings;
void setup(int enabled) {
    settings.native_module_name="svc";
    settings.native_symbols=table;
    settings.n_native_symbols=1;
    wasm_runtime_full_init(&settings);
}
"""
    if change == "outside":
        code += "void modify(void) { settings.n_native_symbols=0; }"
    elif change == "escape":
        code = code.replace(
            "    wasm_runtime_full_init", "    save(&settings); wasm_runtime_full_init"
        )
    elif change == "conditional":
        code = code.replace(
            "    settings.n_native_symbols", "    if (enabled) settings.n_native_symbols"
        )
    rows, issues = providers([extract(tmp_path, code)])
    assert bool(rows) == valid and bool(issues) != valid


@pytest.mark.parametrize(
    "count_type,argument,valid",
    [
        ("int", "(unsigned)count", True),
        ("unsigned", "(unsigned long long)count", True),
        ("unsigned long long", "(unsigned)count", False),
        ("unsigned", "(unsigned char)count", False),
        ("unsigned", "(_Bool)count", False),
        ("int", "(unsigned)-count", False),
    ],
)
def test_loop_count_conversion_preserves_the_proved_range(tmp_path, count_type, argument, valid):
    code = SOURCE.replace("unsigned i=0;", "int i=0;")
    code = code.replace("unsigned count=", count_type + " count=")
    code = code.replace("name, table, count)", "name, table, " + argument + ")")
    if count_type == "unsigned long long":
        code = code.replace("unsigned getter(", "unsigned long long getter(")
        code = code.replace("unsigned (*get)", "unsigned long long (*get)")
    rows, issues = providers([extract(tmp_path, code)])
    assert bool(rows) == valid and bool(issues) != valid


def test_mutable_rows_cannot_escape_in_a_global_initializer(tmp_path):
    code = SOURCE.replace("static const struct Module", "static struct Module")
    code += "\nstatic struct Module *saved=modules; void alter(void){saved[0].get=0;}"
    assert providers([extract(tmp_path, code)])[1]


@pytest.mark.parametrize(
    "alias",
    [
        'extern struct Module mirror[2] __attribute__((alias("modules")));',
        'extern struct Module mirror[] __asm__("modules");',
        '__asm__(".set mirror,modules");',
    ],
)
def test_private_module_rows_need_a_single_storage_identity(tmp_path, alias):
    code = SOURCE.replace("static const struct Module", "static struct Module") + "\n" + alias
    rows, issues = providers([extract(tmp_path, code)])
    assert not rows and issues


@pytest.mark.parametrize(
    "alias",
    [
        'extern RuntimeInitArgs mirror __attribute__((alias("settings")));',
        'extern RuntimeInitArgs mirror __asm__("settings");',
    ],
)
@pytest.mark.parametrize("has_table", [False, True])
def test_static_initializer_aliases_prevent_private_field_proofs(tmp_path, alias, has_table):
    fields = (
        'settings.native_module_name="svc"; settings.native_symbols=table; settings.n_native_symbols=1;'
        if has_table
        else ""
    )
    code = REGISTRATION + """
typedef struct {const char *native_module_name; NativeSymbol *native_symbols;
                unsigned n_native_symbols;} RuntimeInitArgs;
extern int wasm_runtime_full_init(RuntimeInitArgs *);
static RuntimeInitArgs settings;
ALIAS
void setup(void) { FIELDS wasm_runtime_full_init(&settings); }
"""
    rows, issues = providers(
        [extract(tmp_path, code.replace("ALIAS", alias).replace("FIELDS", fields))]
    )
    assert not rows and issues


@pytest.mark.parametrize(
    "alias",
    [
        'extern _Bool mirror __attribute__((alias("ready")));',
        'extern _Bool mirror __asm__("ready");',
    ],
)
def test_repeat_guard_aliases_cannot_claim_an_unchanged_flag(tmp_path, alias):
    code = REGISTRATION + """
static _Bool ready;
ALIAS
_Bool setup(void) {
    if (ready) return 1;
    if (!wasm_runtime_register_natives("svc",table,1)) return 0;
    ready=1;
    return 1;
}
"""
    rows, issues = providers([extract(tmp_path, code.replace("ALIAS", alias))])
    assert not rows and issues


@pytest.mark.parametrize(
    "mutation",
    [
        "modules[0].get=0;",
        "struct Module *p=&modules[0]; p->get=0;",
        "struct Module *p=modules; *p=(struct Module){0};",
    ],
)
def test_mutable_rows_reject_writes_through_ordinary_pointer_aliases(tmp_path, mutation):
    code = SOURCE.replace("static const struct Module", "static struct Module")
    code += "\nvoid change(void) { " + mutation + " }"
    rows, issues = providers([extract(tmp_path, code)])
    assert not rows and issues


@pytest.mark.parametrize(
    "step,valid",
    [
        ("_Bool result=CALL; if (!result) return 0;", True),
        ("_Bool result=(CALL); if (result==0) return 0;", True),
        ("_Bool result=CALL; result=1; if (!result) return 0;", False),
        ("_Bool result=CALL; if (!result) return 1;", False),
        ("_Bool result=CALL; if (result) return 0;", False),
    ],
)
def test_loop_result_declaration_needs_an_unchanged_failure_test(tmp_path, step, valid):
    call = "wasm_runtime_register_natives(name, table, count)"
    source = SOURCE.replace(f"if (!{call}) return 0;", step.replace("CALL", call))
    rows, issues = providers([extract(tmp_path, source)])
    assert bool(rows) == valid and bool(issues) != valid


def test_result_cannot_use_a_getter_that_only_runs_after_registration(tmp_path):
    code = SOURCE.replace("unsigned count=modules[i].get(&table);", "unsigned count; _Bool result;")
    code = code.replace(
        "if (!wasm_runtime_register_natives(name, table, count)) return 0;",
        "result=wasm_runtime_register_natives(name, table, count); "
        "count=modules[i].get(&table); if (!result) return 0;",
    )
    rows, issues = providers([extract(tmp_path, code)])
    assert issues and not rows


@pytest.mark.parametrize(
    "step",
    [
        "if (!wasm_runtime_init()) {} else return;",
        "if (wasm_runtime_init()) return;",
        "if (ready && !wasm_runtime_init()) {} else return;",
    ],
)
def test_void_exit_must_actually_test_for_failure(tmp_path, step):
    source = REGISTRATION + f"""
extern int wasm_runtime_init(void);
void setup(int ready) {{
    {step}
    wasm_runtime_register_natives("svc", table, 1);
}}
"""
    rows, errors = providers([extract(tmp_path, source)])
    assert not rows and errors


def test_success_result_cannot_be_set_between_the_guard_and_registration(tmp_path):
    source = REGISTRATION + """
extern _Bool start_board(void);
_Bool setup(void) {
    _Bool result=0;
    if (!start_board()) goto done;
    result=1;
    if (!wasm_runtime_register_natives("svc", table, 1)) goto done;
done:
    return result;
}
"""
    rows, errors = providers([extract(tmp_path, source)])
    assert not rows and errors


def test_escaping_the_result_before_the_loop_loses_the_failure_proof(tmp_path):
    code = SOURCE.replace(
        "int register_all(void) {", "int register_all(void) { _Bool result, *alias=&result;"
    )
    code = code.replace(
        "if (!wasm_runtime_register_natives(name, table, count)) return 0;",
        "result=wasm_runtime_register_natives(name, table, count); *alias=1; if (!result) return 0;",
    )
    rows, errors = providers([extract(tmp_path, code)])
    assert not rows and errors
