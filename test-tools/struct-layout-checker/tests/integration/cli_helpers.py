"""Build C fixtures and run the checker as an external command."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

from ..ast_helpers import NATIVE_SYMBOLS
from ..paths import ROOT, TOOL_DIR

SAMPLE = ROOT / "samples/wasm-host-struct-consistent"
SDK = Path("/opt/wasi-sdk")


def build_guest(source, build, target, *flags):
    compiler = SDK / "bin/clang"
    resource = subprocess.check_output([compiler, "-print-resource-dir"], text=True).strip()
    command = [
        str(compiler),
        "--target=" + target,
        "--sysroot=" + str(SDK / "share/wasi-sysroot"),
        "-resource-dir=" + resource,
        *flags,
        "-c",
        str(source),
        "-o",
        "guest.o",
    ]
    subprocess.run(command, cwd=build, check=True)
    (build / "guest_commands.json").write_text(
        json.dumps([{"directory": str(build), "file": str(source), "arguments": command}])
    )
    link_guest(build)


def link_guest(build):
    subprocess.run(
        [
            SDK / "bin/wasm-ld",
            "--no-entry",
            "--allow-undefined",
            "--export=run",
            "guest.o",
            "-o",
            "main.wasm",
        ],
        cwd=build,
        check=True,
    )


def build_native(build, *flags, compiler="gcc"):
    args = [shutil.which(compiler), *flags, "-c", "native.c", "-o", "native.o"]
    subprocess.run(args, cwd=build, check=True)
    (build / "compile_commands.json").write_text(
        json.dumps([{"directory": str(build), "file": "native.c", "arguments": args}])
    )


NATIVE_API = "typedef struct WASMExecEnv *wasm_exec_env_t;\n" + NATIVE_SYMBOLS


def build_api(build, guest, wrapper, signature, *, compiler="gcc", flags=()):
    """Link a guest calling env.api and register its native function named wrap."""
    source = build / "guest.c"
    source.write_text(guest)
    registration = """
static NativeSymbol table[] = {{"api", wrap, "SIGNATURE", 0}};
void install(void) { wasm_runtime_register_natives("env", table, 1); }
"""
    (build / "native.c").write_text(
        NATIVE_API + wrapper + registration.replace("SIGNATURE", signature)
    )
    build_guest(source, build, "wasm32")
    build_native(build, *flags, compiler=compiler)


def build_sample(tmp, change=None):
    for header in (SAMPLE / "shared").glob("*.h"):
        shutil.copy(header, tmp)
    host = (
        (SAMPLE / "src/native_impl.c").read_text()
        + """
void register_app(void) {
    wasm_runtime_register_natives("env", native_symbols,
                                  sizeof(native_symbols) / sizeof(native_symbols[0]));
}
"""
    )
    guest = (SAMPLE / "wasm-app/main.c").read_text()
    if change == "wrapper":
        host = host.replace("env, int value)", "env, long long value)")
    if change == "signature":
        host = host.replace('"(i)", NULL', '"(I)", NULL')
    if change == "guest":
        guest = guest.replace("print_int(int value)", "print_int(long long value)")
    if change == "wide_enum":
        # Keep the layout and low 64 bits identical on both targets.
        header = tmp / "struct_inconsistent.h"
        text = header.read_text().replace(
            "enum device_status {", "enum device_status : unsigned __int128 {"
        )
        header.write_text(
            text.replace(
                "DEV_STATUS_STANDBY = 2,",
                """
#ifdef __wasm__
    DEV_STATUS_STANDBY = 2,
#else
    DEV_STATUS_STANDBY = ((unsigned __int128)1 << 100) + 2,
#endif""",
            )
        )
    if change == "missing":
        host = host.replace('"print_int"', '"renamed"')
    if change == "opaque":
        host = host.replace("struct sensor_report *rpt", "void *rpt").replace(
            '"process_report", process_report_native, "(*~)i"',
            '"process_report", process_report_native, "(*i)i"',
        )
    (tmp / "native.c").write_text(host)
    (tmp / "guest.c").write_text(guest)
    flags = ["-I" + str(ROOT / "core/iwasm/include")]
    if change in ("short", "32bit"):
        flags += ["-fshort-enums" if change == "short" else "-m32"]
    build_native(tmp, "--target=x86_64-linux-gnu", *flags, compiler="clang")
    build_guest(tmp / "guest.c", tmp, "wasm32", "-g")


def run_cli(build, command, *options):
    """Run a JSON command and require agreement between process and report status."""
    args = [sys.executable, TOOL_DIR / "main.py", command, "--format", "json", *options]
    proc = subprocess.run(args, cwd=build, capture_output=True, text=True)
    assert proc.stdout, proc.stderr
    result = json.loads(proc.stdout)
    assert result["exit_code"] == proc.returncode
    return result


def invoke(build, command="check", *options, native_db=None, guest_db=None, native_source=None):
    """Run the checker against the single-app fixture."""
    args = []
    if command in ("check", "layout"):
        args += ["--wasm", "main.wasm"]
    if native_source:
        args += ["--native-source", native_source]
    if native_db:
        args += ["--native-db", native_db]
    if guest_db:
        args += ["--guest-db", guest_db]
    return run_cli(build, command, *args, *options)
