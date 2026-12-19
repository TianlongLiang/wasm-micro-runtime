"""Exercise additional lookup and initialization forms from the follow-up review."""

import pytest

from utils.checks.bindings import providers

from ..ast_helpers import REGISTRATION, extract
from .test_table_registration import REAL


@pytest.mark.parametrize(
    "body,valid",
    [
        ("const NativeSymbol *r=&items[n-1]; return r->symbol != 0;", True),
        ("const NativeSymbol *r=items+n-1; const NativeSymbol *s=r; return !!s->func_ptr;", True),
        ("for (; n; --n,items++) if (!items->signature) return 0; return 1;", True),
        ("while (n--) { if (items->symbol) return 1; ++items; } return 0;", True),
        ("const NativeSymbol *r=&items[0]; save(r); return 1;", False),
        ("const NativeSymbol *r=items; r=0; return 1;", False),
        ("const NativeSymbol *r=items; ((NativeSymbol *)r)->func_ptr=0; return 1;", False),
        ("save(items++); return 0;", False),
        ("save(&items); return 0;", False),
    ],
)
def test_local_rows_and_walks_must_stay_read_only(tmp_path, body, valid):
    code = REGISTRATION + """
extern void save(const void *);
static int listed(const NativeSymbol *items, unsigned n) { BODY }
void install(void) {
    listed(table, 1);
    wasm_runtime_register_natives("port", table, 1);
}
"""
    rows, errors = providers([extract(tmp_path, code.replace("BODY", body))])
    assert bool(rows) == valid and bool(errors) != valid


@pytest.mark.parametrize(
    "before,after,valid",
    [
        ("do { if (!i) break; log_error(name); } while (0);", "", True),
        ("do { if (i) continue; log_error(name); } while (0);", "", True),
        ("do { if (i) break; i++; } while (0);", "", False),
        ("do { log_error(name); } while (i);", "", False),
        ("do { if (!i) return 0; } while (0);", "", False),
        ("", "if (!count) continue;", True),
        ("", "if (count == 0) { continue; }", True),
        ("if (!count) continue;", "", False),
        ("", "if (!i) continue;", False),
        ("", "if ((unsigned char)count == 0) continue;", False),
        ("", "if (!count) { log_error(name); continue; }", False),
        ("", "if (!count) break;", False),
    ],
)
def test_loop_must_visit_every_nonempty_row(tmp_path, before, after, valid):
    getter = "count=modules[i].get(&table);"
    source = REAL.replace(getter, before + getter + after).replace("count && !wasm_", "!wasm_")
    rows, errors = providers([extract(tmp_path, source)])
    assert len(rows) == (2 if valid else 0)
    assert bool(errors) != valid


INIT = REGISTRATION + """
typedef struct {
    unsigned options;
    const char *native_module_name;
    NativeSymbol *native_symbols;
    unsigned n_native_symbols;
} RuntimeInitArgs;
extern int wasm_runtime_full_init(RuntimeInitArgs *);
extern void escape(void *);
extern void *memset(void *, int, __SIZE_TYPE__);
static void prepare(RuntimeInitArgs *p) { PREPARE }
GLOBAL
void setup(void) {
    LOCAL
    prepare(&config);
    wasm_runtime_full_init(&config);
    wasm_runtime_register_natives("port",table,1);
}
LATER
"""


@pytest.mark.parametrize(
    "storage,prepare,later,valid",
    [
        ("local", "p->options=8;", "", True),
        ("global", "p->options=8;", "", True),
        ("static", "p->options=8;", "", True),
        ("uninitialized", "memset(p,0,sizeof(*p)); p->options=1;", "", True),
        ("uninitialized", "p->options=8;", "", False),
        ("global", "p->options=8;", "void update(void){config.n_native_symbols=1;}", False),
        ("global", "p->options=8;", "void update(void){escape(&config);}", False),
        ("local", "p->n_native_symbols=1;", "", False),
        ("local", "escape(p);", "", False),
        ("global", "escape(&p->native_symbols);", "", False),
        ("static", 'p->native_module_name="other";', "", False),
        ("global", "p->native_symbols=table;", "", False),
        ("uninitialized", "memset(p,0,sizeof(p));", "", False),
    ],
)
def test_runtime_setup_helpers_must_preserve_empty_registration_fields(
    tmp_path, storage, prepare, later, valid
):
    local = {
        "global": "",
        "static": "static RuntimeInitArgs config;",
        "local": "RuntimeInitArgs config = {0};",
        "uninitialized": "RuntimeInitArgs config;",
    }
    code = INIT.replace("PREPARE", prepare).replace("LATER", later).replace("LOCAL", local[storage])
    code = code.replace("GLOBAL", "static RuntimeInitArgs config;" if storage == "global" else "")
    rows, errors = providers([extract(tmp_path, code)])
    assert bool(errors) != valid
    if valid:
        assert [r["module"] for r in rows] == ["port"]


@pytest.mark.parametrize(
    "flag,before,after,other,valid",
    [
        ("static _Bool ready;", "", "ready=1;", "", True),
        ("static int ready=0;", "", "ready=1;", "", True),
        ("static _Bool ready=1;", "", "ready=1;", "", False),
        ("static _Bool ready;", "ready=1;", "", "", False),
        ("static _Bool ready;", "", "ready=1;", "void reset(void){ready=0;}", False),
        ("static _Bool ready;", "", "ready=1;", "void alter(void){save(&ready);}", False),
        ("static _Bool ready;", "", "if (option) ready=1;", "", False),
        ("static _Bool ready;", "", "", "", False),
        ("_Bool ready;", "", "ready=1;", "", False),
    ],
)
def test_success_guard_requires_a_private_flag_set_after_registration(
    tmp_path, flag, before, after, other, valid
):
    code = REGISTRATION + f"""
extern void save(void *);
{flag}
_Bool setup(int option) {{
    if (ready) return 1;
    {before}
    if (!wasm_runtime_register_natives("port",table,1)) return 0;
    {after}
    return 1;
}}
{other}
"""
    rows, errors = providers([extract(tmp_path, code)])
    assert bool(rows) == valid and bool(errors) != valid


@pytest.mark.parametrize(
    "clear,valid",
    [
        ("return __builtin___memset_chk(p,c,n,__builtin_dynamic_object_size(p,0));", True),
        ("return __builtin_memset(p,c,n);", True),
        ("return __builtin_memset(p,c,n-1);", False),
        ("return __builtin_memset(p,3,n);", False),
        ("return p;", False),
    ],
)
def test_runtime_initializer_requires_a_real_whole_object_clear(tmp_path, clear, valid):
    code = INIT.replace("PREPARE", "").replace("GLOBAL", "").replace("LATER", "")
    code = code.replace("LOCAL", "RuntimeInitArgs config;")
    code = code.replace("prepare(&config);", "memset(&config, 0, sizeof config);")
    code = code.replace(
        "extern void *memset(void *, int, __SIZE_TYPE__);",
        "extern inline void *memset(void *p, int c, __SIZE_TYPE__ n) {" + clear + "}",
    )
    rows, errors = providers([extract(tmp_path, code)])
    assert len(rows) == 1 and bool(errors) != valid
