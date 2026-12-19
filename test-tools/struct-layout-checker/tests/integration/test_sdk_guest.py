"""Guest SDK facades must preserve the ABI and expose shared pointer types."""

import pytest

from utils.checks.signatures import check_lowering
from utils.compiler.discovery import read_imports, read_units

from ..ast_helpers import extract
from ..paths import ROOT
from .cli_helpers import build_guest


def test_wasi_nn_header_preserves_guest_result_type(tmp_path):
    include = ROOT / "core/iwasm/libraries/wasi-nn/include"
    source = tmp_path / "guest.c"
    source.write_text("""
#include "wasi_ephemeral_nn.h"
int run(void) { return wasi_ephemeral_nn_compute(0); }
""")
    build_guest(source, tmp_path, "wasm32", "-I" + str(include), "-Werror=implicit-int")
    (imp,) = read_imports(tmp_path / "main.wasm")
    assert (imp["module"], imp["field"]) == ("wasi_ephemeral_nn", "compute")
    (unit,) = read_units(tmp_path / "guest_commands.json", "guest")
    function = next(f for f in unit["functions"] if f["name"] == "wasi_ephemeral_nn_compute")
    assert function["result"]["kind"] == "enum"
    assert not check_lowering(function, imp)


def test_wasm32_variadic_buffer_matches_real_linked_signature(tmp_path):
    from utils.checks.guest import find_candidates

    facts = extract(
        tmp_path,
        """
__attribute__((import_module("log"),import_name("log")))
int log_message(int level, const char *format, ...);
int run(void) {return log_message(1, "%d", 42);}
""",
        mode="guest",
        flags=("--target=wasm32-unknown-unknown",),
    )
    build_guest(tmp_path / "fixture.c", tmp_path, "wasm32")
    (imp,) = read_imports(tmp_path / "main.wasm")
    assert imp["params"] == ["i32"] * 3
    fn, _ = find_candidates(imp, [facts])[0]
    assert fn["params"][-1]["kind"] == "pointer"
    assert check_lowering(fn, imp) == []
    assert check_lowering(fn, dict(imp, params=["i32"] * 2))


def test_libc_import_does_not_block_shared_record_layout(tmp_path):
    from .cli_helpers import build_native, invoke

    (tmp_path / "shared.h").write_text("typedef struct Data { unsigned value; } Data;\n")
    (tmp_path / "native.c").write_text('#include "shared.h"\n')
    (tmp_path / "guest.c").write_text("""
#include <stdlib.h>
#include "shared.h"
extern int send(Data *);
int run(void) { Data *p = calloc(1, sizeof(Data)); return send(p); }
""")
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32-wasi", "-O1")
    build_native(tmp_path)
    result = invoke(tmp_path, "layout")
    assert result["exit_code"] == 0, result
    assert result["coverage"]["records_checked"] == 1
    imp = next(i for i in result["imports"] if i["field"] == "calloc")
    assert imp["status"] == "skipped"


def test_linked_raw_bypass_cannot_verify_an_unused_facade(tmp_path):
    from .cli_helpers import build_native, invoke

    source = tmp_path / "guest.c"
    source.write_text("""
typedef struct {unsigned a,b;} Payload;
__attribute__((import_module("env"),import_name("read"))) extern int raw(unsigned);
static inline int typed(Payload*p){return raw((unsigned)p);}
int run(void){unsigned value=7;return raw((unsigned)&value);}
""")
    (tmp_path / "native.c").write_text("""
typedef void *wasm_exec_env_t;
typedef struct {unsigned a,b;} Payload;
typedef struct NativeSymbol {const char *symbol;void *func_ptr;const char *signature;void *attachment;} NativeSymbol;
int read_native(wasm_exec_env_t env,Payload *p){return p->b;}
static NativeSymbol symbols[]={{"read",read_native,"(*)i",0}};
extern int wasm_runtime_register_natives(const char*,NativeSymbol*,unsigned);
void install(void){wasm_runtime_register_natives("env",symbols,1);}
""")
    build_guest(source, tmp_path, "wasm32")
    build_native(tmp_path, compiler="clang")
    report = invoke(tmp_path)
    assert report["exit_code"] == 2
    assert not report["imports"][0]["records"]
    assert any(
        f["code"] == "MEMORY_ROLE" and "bypasses" in f["message"] for f in report["findings"]
    )


@pytest.mark.parametrize("discard", ["", "(void)"])
@pytest.mark.parametrize("result", ["int", "long long"])
def test_discarded_import_result_still_uses_linked_abi(tmp_path, discard, result):
    from .cli_helpers import build_native, invoke

    guest = tmp_path / "guest.c"
    guest.write_text(f"""
struct Data {{ int value; }};
__attribute__((import_module("env"), import_name("send")))
extern {result} raw(unsigned);
static void send(struct Data *p) {{ {discard}raw((unsigned)p); }}
int run(void) {{ struct Data d = {{1}}; send(&d); return 0; }}
""")
    (tmp_path / "native.c").write_text("""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {const char *symbol; void *func_ptr;
    const char *signature; void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
struct Data { int value; };
static int wrap(wasm_exec_env_t env, struct Data *p) { return p->value; }
static NativeSymbol table[] = {{"send", wrap, "(*)i", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
""")
    build_guest(guest, tmp_path, "wasm32")
    build_native(tmp_path)
    report = invoke(tmp_path)
    assert report["coverage"]["records_checked"] == 1
    assert report["exit_code"] == (0 if result == "int" else 1), report
    assert [f["code"] for f in report["findings"]] == ([] if result == "int" else ["IMPORT_TYPE"])
    assert invoke(tmp_path, "layout")["exit_code"] == 0


@pytest.mark.parametrize(
    "module,field",
    [
        ("env", "label"),
        ("svc", "label"),
        ("svc", "explicit"),
    ],
)
@pytest.mark.parametrize("mode", ["direct", "facade", "bypass"])
def test_guest_assembly_label_selects_linked_name(tmp_path, module, field, mode):
    from .cli_helpers import build_native, invoke

    attrs = "" if module == "env" else '__attribute__((import_module("svc")))'
    if field == "explicit":
        attrs += '__attribute__((import_name("explicit")))'
    argument = "struct Data *" if mode == "direct" else "unsigned"
    facade = (
        ""
        if mode == "direct"
        else ("static int typed(struct Data *p) { return source_name((unsigned)p); }")
    )
    call = {
        "direct": "source_name(&d)",
        "facade": "typed(&d)",
        "bypass": "source_name((unsigned)&d)",
    }[mode]
    source = tmp_path / "guest.c"
    source.write_text(f"""
struct Data {{ int value; }};
extern int source_name({argument}) __asm__("label") {attrs};
{facade}
int run(void) {{ struct Data d = {{1}}; return {call}; }}
""")
    (tmp_path / "native.c").write_text(f"""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {{const char *symbol; void *func_ptr;
    const char *signature; void *attachment;}} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
struct Data {{ int value; }};
static int wrap(wasm_exec_env_t env, struct Data *p) {{ return p->value; }}
static NativeSymbol table[] = {{{{"{field}", wrap, "(*)i", 0}}}};
void install(void) {{ wasm_runtime_register_natives("{module}", table, 1); }}
""")
    build_guest(source, tmp_path, "wasm32")
    build_native(tmp_path)
    report = invoke(tmp_path)
    (imp,) = report["imports"]
    assert (imp["module"], imp["field"]) == (module, field)
    if mode == "bypass":
        assert report["exit_code"] == 2
        assert [f["code"] for f in report["findings"]] == ["MEMORY_ROLE"]
    else:
        assert report["exit_code"] == 0, report
        assert report["coverage"]["records_checked"] == 1
        assert invoke(tmp_path, "layout")["exit_code"] == 0
