"""Approximate the documented ccac interface using real 32-bit C object files.

The driver permits vendor flags, -E and -c only. It uses x86 ILP32, so its
double alignment and enum widths differ from the Arm discovery model.
"""

import json
import subprocess
import sys

import pytest

from ..paths import TOOL_DIR
from .cli_helpers import build_guest, invoke


def arc_build(tmp, size=4, enum_flags="-fno-short-enums"):
    driver = tmp / "ccac"
    driver.write_text(f"""#!/bin/sh
if [ "$1" = "-Hnocopyr" ]; then
    shift
else
    case " $* " in
        *" -E "*) echo 'Demo compiler banner' ;;
    esac
fi
[ "$1" = "-arcv2hs" ] || exit 8
shift
case " $* " in
   *" -E "*) ;;
   *" -c "*) set -- -include intrinsics.h "$@" ;;
   *) exit 9 ;;
esac
exec clang -m32 -Werror -D__CCAC__=1 -D__LITTLE_ENDIAN__=1 {enum_flags} "$@"
""")
    driver.chmod(0o755)
    (tmp / "intrinsics.h").write_text(
        "unsigned _lr(unsigned); void _sr(unsigned, unsigned); void _nop(void);\n"
    )
    header = """typedef enum State { INIT, DONE } State;
typedef struct { unsigned count; State state; } Payload;
"""
    (tmp / "native.c").write_text(
        header
        + """
#ifndef __CCAC__
#error Must use the build compiler
#endif
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {const char *symbol; void *func_ptr; const char *signature; void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static inline unsigned reg_read(void) { _nop(); _sr(1, 2); return _lr(1); }
static State step(wasm_exec_env_t env, State x, Payload *p) { return p->state; }
static NativeSymbol syms[] = {{"step", step, "(i*)i", 0}};
void register_all(void) { wasm_runtime_register_natives("env", syms, 1); }
"""
    )
    (tmp / "guest.c").write_text(
        header
        + """
extern State step(State x, Payload *p);
int run(void) { Payload p = {0}; return step(INIT, &p); }
"""
    )
    build_guest(tmp / "guest.c", tmp, "wasm32")
    args = [str(driver), "-arcv2hs", "-Os", "-c", "native.c", "-o", "native.o"]
    if size != 4:
        args[2:2] = ["-U__SIZEOF_POINTER__", "-D__SIZEOF_POINTER__=" + str(size)]
    subprocess.run(args, cwd=tmp, check=True)
    (tmp / "compile_commands.json").write_text(
        json.dumps([{"directory": str(tmp), "file": "native.c", "arguments": args}])
    )


@pytest.mark.parametrize("quiet", [False, True])
def test_ccac_preprocesses_and_measures_the_real_enum_abi(tmp_path, quiet):
    arc_build(tmp_path)
    if quiet:
        db = tmp_path / "compile_commands.json"
        entries = json.loads(db.read_text())
        entries[0]["arguments"].insert(1, "-Hnocopyr")
        db.write_text(json.dumps(entries))
    for mode in ("lint", "check"):
        result = invoke(tmp_path, mode)
        assert result["exit_code"] == 0, result
        assert result["coverage"]["providers"] == 1
    assert result["coverage"]["records_checked"] == 1
    assert result["coverage"]["verified"] == 1


def test_ccac_short_enums_do_not_inherit_32_bit_signature(tmp_path):
    arc_build(tmp_path, enum_flags="-fshort-enums")
    result = invoke(tmp_path)
    assert result["exit_code"] != 0
    assert any(f["code"] == "WRAPPER_NARROW" for f in result["findings"])
    assert any(f["path"] == "param[1].state" for f in result["findings"])


def test_ccac_requires_known_pointer_model(tmp_path):
    arc_build(tmp_path, size=8)
    report = invoke(tmp_path, "lint")
    assert report["exit_code"] == 2
    assert "ILP32" in report["findings"][0]["message"]


@pytest.mark.parametrize("as_command", [True, False])
def test_windows_database_remaps_driver_sources_and_includes(tmp_path, as_command):
    arc_build(tmp_path)
    db = tmp_path / "compile_commands.json"
    (entry,) = json.loads(db.read_text())
    source = tmp_path / "native.c"
    inc = tmp_path / "SDK headers"
    inc.mkdir()
    (inc / "api.h").write_text(source.read_text())
    source.write_text('#include "api.h"\n')
    entry.update(directory=r"C:\work", file=r"C:\work\native.c")
    args = entry["arguments"]
    args[0] = r"D:\tools\ccac.exe"
    args[args.index("native.c")] = entry["file"]
    args.insert(2, r"-IC:\work\SDK headers")
    if as_command:
        entry["command"] = subprocess.list2cmdline(entry.pop("arguments"))
    db.write_text(json.dumps([entry]))
    original = db.read_bytes()
    proc = subprocess.run(
        [
            sys.executable,
            TOOL_DIR / "main.py",
            "check",
            "--wasm",
            "main.wasm",
            "--native-path-map",
            f"C:/work={tmp_path}",
            "--native-path-map",
            f"D:/tools/ccac.exe={tmp_path}/ccac",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "verified=1" in proc.stdout
    assert original == db.read_bytes()


def test_negative_enum_pointee_is_signed_on_the_actual_target(tmp_path):
    arc_build(tmp_path)
    for stem in ("native", "guest"):
        p = tmp_path / (stem + ".c")
        s = p.read_text().replace("INIT, DONE", "INIT=-1, DONE=3")
        s = s.replace("State x", "State *x").replace('"(i*)i"', '"(**)i"')
        p.write_text(s.replace("return step(INIT, &p);", "State x=INIT; return step(&x, &p);"))
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32")
    result = invoke(tmp_path)
    assert result["exit_code"] == 0, result["findings"]


@pytest.mark.parametrize("via_getter", [False, True])
def test_surrogate_layout_cannot_invent_a_provider(tmp_path, via_getter):
    arc_build(tmp_path)
    source = tmp_path / "native.c"
    body = source.read_text().split("static NativeSymbol syms[]")[0]
    body += """
struct Model { char tag; unsigned long long value; };
_Static_assert(sizeof(void *) == 4, "ILP32");
static NativeSymbol syms[] = {{"other", step, "(i*)i", 0}, {"step", step, "(i*)i", 0}};
"""
    # The parser sees 16 bytes, the real build compiler sees 12.
    count = "sizeof(struct Model) == 16 ? 2 : 1"
    if via_getter:
        body += "unsigned getter(NativeSymbol **out) { *out = syms; return " + count + "; }\n"
        body += 'void install(void) { NativeSymbol *p; unsigned n = getter(&p); wasm_runtime_register_natives("env", p, n); }'
    else:
        body += 'void install(void) { wasm_runtime_register_natives("env", syms, ' + count + "); }"
    source.write_text(body)
    result = invoke(tmp_path)
    assert result["exit_code"] == 2, result
    assert any(f["code"] in ("GETTER_UNRESOLVED", "PROVIDER_DYNAMIC") for f in result["findings"])
    assert not any(f["code"] == "MISSING_PROVIDER" for f in result["findings"])


def test_ccac_marker_macro_does_not_require_a_value(tmp_path):
    arc_build(tmp_path)
    driver = tmp_path / "ccac"
    driver.write_text(
        driver.read_text()
        .replace("exec clang", "clang")
        .replace(' "$@"\n', """ "$@" | sed 's/[[:blank:]]*$//'\n""")
        .replace("-D__CCAC__=1", "-D__CCAC__=")
    )
    result = invoke(tmp_path)
    assert result["exit_code"] == 0, result


def test_anonymous_enum_parameter_remains_unverified_without_type_name(tmp_path):
    arc_build(tmp_path)
    source = tmp_path / "native.c"
    body = source.read_text()
    body = body.replace("State x", "enum { ZERO, LAST } x")
    source.write_text(body)
    from utils.checks.bindings import providers
    from utils.compiler.ccac import measure_wrappers
    from utils.compiler.discovery import read_units

    rows, errors = providers(read_units(tmp_path, "native"))
    assert not errors
    measure_wrappers(rows)
    assert "anonymous" in rows[0]["function"]["probe_error"]


def test_one_unnameable_type_cannot_abort_other_wrapper_measurements(tmp_path):
    from utils.checks.bindings import providers
    from utils.compiler.ccac import measure_wrappers
    from utils.compiler.discovery import read_units

    arc_build(tmp_path)
    rows, errors = providers(read_units(tmp_path, "native"))
    assert not errors
    good = rows[0]
    import copy

    bad = copy.deepcopy(good)
    bad["function"]["name"] = "missing_function"
    bad["function"]["params"][1]["spelling"] = "missing_type"
    measure_wrappers([bad, good])
    assert bad["function"].get("probe_error")
    assert not good["function"].get("probe_error")
    assert good["function"]["params"][1]["size"] == 4


def test_unnameable_wrapper_leaves_other_imports_verified(tmp_path):
    # Model a toolchain that allows function-local enum types in a prototype.
    arc_build(tmp_path, enum_flags="-fno-short-enums -Wno-visibility")
    native = tmp_path / "native.c"
    s = native.read_text().replace(
        "static NativeSymbol syms[] = {",
        "static int post(wasm_exec_env_t env, enum { STOP, GO } v) { return v; }\n"
        'static NativeSymbol syms[] = {{"post", post, "(i)i", 0},',
    )
    native.write_text(s.replace("syms, 1", "syms, 2"))
    (entry,) = json.loads((tmp_path / "compile_commands.json").read_text())
    subprocess.run(entry["arguments"], cwd=tmp_path, check=True)
    guest = tmp_path / "guest.c"
    s = guest.read_text().replace("int run(void)", "extern int post(unsigned); int run(void)")
    guest.write_text(s.replace("return step(", "return post(1) + step("))
    build_guest(guest, tmp_path, "wasm32")
    report = invoke(tmp_path)
    assert report["exit_code"] == 2, report
    assert {r["field"]: r["status"] for r in report["imports"]} == {
        "step": "verified",
        "post": "unverified",
    }
    assert [f["code"] for f in report["findings"]] == ["WRAPPER_EVIDENCE"]
    lint = invoke(tmp_path, "lint")
    assert lint["exit_code"] == 2
    assert [(f["field"], f["code"]) for f in lint["findings"]] == [("post", "WRAPPER_EVIDENCE")]


@pytest.mark.parametrize(
    "outer,inner,typename",
    [
        ("typedef unsigned Word;", "typedef unsigned long long Word;", "Word"),
        ("enum Kind { READY = 1 };", "enum Kind { READY = 2 };", "enum Kind"),
    ],
)
def test_vendor_probe_cannot_bind_a_local_scalar_to_an_outer_name(tmp_path, outer, inner, typename):
    arc_build(tmp_path)
    source = tmp_path / "native.c"
    source.write_text(
        outer
        + "\n"
        + source.read_text().replace(
            "Payload *p) { return p->state; }",
            "void *p) { " + inner + " return (State)*(" + typename + " *)p; }",
        )
    )
    assert invoke(tmp_path, "lint")["exit_code"] == 0
    interface = invoke(tmp_path)
    assert interface["exit_code"] == 2
    assert [f["code"] for f in interface["findings"]] == ["MEMORY_ROLE"]
    report = invoke(tmp_path, "check", "--implementation")
    assert report["exit_code"] == 2, report
    assert any(
        f["code"] == "WRAPPER_EVIDENCE" and "scope" in f["message"] for f in report["findings"]
    )
