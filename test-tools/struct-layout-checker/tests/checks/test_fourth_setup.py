"""Setup success paths with cleanup, status results, and private initialization."""

import pytest

from utils.checks.bindings import providers
from ..ast_helpers import REGISTRATION, extract


@pytest.mark.parametrize("kind", ["labels", "integer", "chain", "clear"])
@pytest.mark.parametrize("bad", [False, True])
def test_setup_fourth_forms(tmp_path, kind, bad):
    prelude = REGISTRATION + """
extern _Bool start_board(void);
extern void stop_board(void);
extern void save(void *);
"""
    if kind in ("labels", "integer"):
        boolean = kind == "labels"
        code = (
            """
RESULT setup(void) {
 RESULT result=INITIAL;
 if (!start_board()) goto done;
 if (!wasm_runtime_register_natives("svc",table,1)) goto fail;
 if (!start_board()) goto fail;
 if (!wasm_runtime_register_natives("status",table,1)) goto fail;
 result=SUCCESS;
 goto done;
fail:
 stop_board();
done:
 return result;
}
""".replace("RESULT", "_Bool" if boolean else "int")
            .replace("INITIAL", "0" if boolean else "-7")
            .replace("SUCCESS", "1" if boolean else "0")
        )
        if bad:
            code = code.replace(" stop_board();", " result=" + ("1" if boolean else "0") + ";")
    elif kind == "chain":
        code = """
_Bool setup(void) {
 _Bool ok=start_board();
 if (ok) {ok=start_board();}
 if (ok) {ok=wasm_runtime_register_natives("svc",table,1);}
 if (ok) {ok=wasm_runtime_register_natives("status",table,1);}
 return ok;
}
"""
        if bad:
            code = code.replace("if (ok) {ok=start_board();}", "if (ok) {ok=1;}")
    else:
        code = """
typedef struct {const char *native_module_name; NativeSymbol *native_symbols;
 unsigned n_native_symbols;} RuntimeInitArgs;
extern int wasm_runtime_full_init(RuntimeInitArgs *);
extern void *memset(void *, int, __SIZE_TYPE__);
static RuntimeInitArgs settings;
_Bool setup(void) {
 memset(&settings,0,sizeof(settings));
 settings.native_module_name="svc";
 settings.native_symbols=table;
 settings.n_native_symbols=1;
 return wasm_runtime_full_init(&settings);
}
"""
        if bad:
            code = code.replace(
                " return wasm_runtime_full_init",
                " memset(&settings,0,sizeof(settings)); return wasm_runtime_full_init",
            )
    rows, issues = providers([extract(tmp_path, prelude + code)])
    assert bool(rows) != bad
    assert bool(issues) == bad


@pytest.mark.parametrize("result_type,initial,success", [("_Bool", "0", "1"), ("int", "-9", "0")])
@pytest.mark.parametrize("mutation", ["early", "escape", "wrong_return", "conditional_set"])
def test_cleanup_status_needs_a_single_late_success(
    tmp_path, result_type, initial, success, mutation
):
    code = REGISTRATION + f"""
extern _Bool start_board(void);
extern void stop_board(void);
extern void save(void *);
{result_type} setup(int enabled) {{
 {result_type} result={initial};
 if (!start_board()) goto done;
 if (!wasm_runtime_register_natives("svc",table,1)) goto fail;
 result={success};
 goto done;
fail: stop_board();
done: return result;
}}
"""
    if mutation == "early":
        code = code.replace(f" result={success};", "").replace(
            " if (!start_board())", f" result={success}; if (!start_board())"
        )
    elif mutation == "escape":
        code = code.replace(" if (!start_board())", " save(&result); if (!start_board())")
    elif mutation == "wrong_return":
        code = code.replace("return result;", f"return {success};")
    else:
        code = code.replace(f" result={success};", f" if(enabled) result={success};")
    rows, issues = providers([extract(tmp_path, code)])
    assert not rows and issues


@pytest.mark.parametrize(
    "clear",
    [
        "memset(&settings,1,sizeof(settings));",
        "memset(&settings,0,sizeof(void *));",
        "if(enabled) memset(&settings,0,sizeof(settings));",
        "save(&settings);",
    ],
)
def test_private_static_clear_rejects_partial_conditional_and_escaping_writes(tmp_path, clear):
    code = REGISTRATION + """
typedef struct {const char *native_module_name; NativeSymbol *native_symbols;
 unsigned n_native_symbols;} RuntimeInitArgs;
extern int wasm_runtime_full_init(RuntimeInitArgs *);
extern void *memset(void *, int, __SIZE_TYPE__);
extern void save(void *);
static RuntimeInitArgs settings;
_Bool setup(int enabled) {
 CLEAR
 settings.native_module_name="svc";
 settings.native_symbols=table;
 settings.n_native_symbols=1;
 return wasm_runtime_full_init(&settings);
}
"""
    rows, issues = providers([extract(tmp_path, code.replace("CLEAR", clear))])
    assert not rows and issues


@pytest.mark.parametrize(
    "step,valid",
    [
        ("if (!start_board()) return;", True),
        ("if (start_board()) return;", False),
        ("if (!start_board()) {} else return;", False),
        ("if (start_status()) return;", False),
    ],
)
def test_void_entry_board_step_tests_a_boolean_failure(tmp_path, step, valid):
    code = REGISTRATION + """
extern _Bool start_board(void);
extern int start_status(void);
void setup(void) {
 STEP
 wasm_runtime_register_natives("svc",table,1);
}
"""
    rows, issues = providers([extract(tmp_path, code.replace("STEP", step))])
    assert bool(rows) == valid and bool(issues) != valid


def test_integer_cleanup_status_cannot_be_returned_as_boolean(tmp_path):
    code = REGISTRATION + """
extern _Bool start_board(void);
_Bool setup(void) {
 int result=-1;
 if (!start_board()) goto done;
 if (!wasm_runtime_register_natives("svc",table,1)) goto done;
 result=0;
done: return result;
}
"""
    rows, issues = providers([extract(tmp_path, code)])
    assert not rows and issues


@pytest.mark.parametrize("shape", ["accessor", "local", "both"])
@pytest.mark.parametrize(
    "mutation",
    ["", "inverted", "early_set", "external_write", "escaped", "reassigned", "extra_step"],
)
def test_repeat_guard_accessor_and_local_are_unchanged_reads(tmp_path, shape, mutation):
    source = REGISTRATION + """
extern void save(void *);
static _Bool ready;
static _Bool is_ready(void) { return ready; }
_Bool setup(void) {
 LOCAL
 if (TEST) return 1;
 if (!wasm_runtime_register_natives("svc",table,1)) return 0;
 ready=1;
 return 1;
}
"""
    test = "is_ready()" if shape == "accessor" else "was_ready"
    local = (
        ""
        if shape == "accessor"
        else "_Bool was_ready=" + ("is_ready()" if shape == "both" else "ready") + ";"
    )
    source = source.replace("LOCAL", local).replace("TEST", test)
    # A direct flag use has no accessor in the selection.
    if shape == "local":
        source = source.replace("static _Bool is_ready(void) { return ready; }", "")
    if mutation == "inverted":
        source = source.replace("if (" + test + ")", "if (!(" + test + "))")
    elif mutation == "early_set":
        source = source.replace("ready=1;", "").replace(" if (", " ready=1; if (", 1)
    elif mutation == "external_write":
        source += "void change(void) {ready=0;}"
    elif mutation == "escaped":
        source = source.replace(" if (", " save(&ready); if (", 1)
    elif mutation == "reassigned":
        if shape == "accessor":
            source = source.replace("return ready;", "ready=1; return ready;")
        else:
            source = source.replace(" if (", " was_ready=1; if (", 1)
    elif mutation == "extra_step":
        if shape == "accessor":
            source = source.replace("return ready;", "save(0); return ready;")
        else:
            source = source.replace(" if (", " save(&was_ready); if (", 1)
    rows, issues = providers([extract(tmp_path, source)])
    assert bool(rows) == (not mutation)
    assert bool(issues) == bool(mutation)


@pytest.mark.parametrize(
    "body",
    [
        "return !ready;",
        "return other;",
        "return ready || other;",
        "return 1;",
        "save(&ready); return ready;",
    ],
)
def test_repeat_accessor_must_return_the_same_flag_without_effects(tmp_path, body):
    code = REGISTRATION + """
extern void save(void *);
static _Bool ready, other;
static _Bool is_ready(void) { BODY }
_Bool setup(void) {
 if (is_ready()) return 1;
 if (!wasm_runtime_register_natives("svc",table,1)) return 0;
 ready=1;
 return 1;
}
"""
    rows, issues = providers([extract(tmp_path, code.replace("BODY", body))])
    assert not rows and issues
