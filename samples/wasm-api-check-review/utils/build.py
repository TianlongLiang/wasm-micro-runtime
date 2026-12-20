"""Compile the dummy guest and native library and record their build commands."""

import json
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
NATIVE_FILES = ["helper.c", "svc_wide.c", "port.c", "status.c"]


def _compile(args, cwd):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        raise subprocess.CalledProcessError(result.returncode, args, result.stdout, result.stderr)


def guest_db(out, cc, app):
    """Compile and link one guest. Return its database directory and module."""
    out.mkdir(parents=True, exist_ok=True)
    src = HERE / "guest/apps" / app
    obj = out / (app + ".o")
    args = [cc, "--target=wasm32-wasi", "-Oz", "-I" + str(HERE / "guest/include"),
            "-I" + str(HERE / "shared"), "-c", str(src), "-o", str(obj)]
    _compile(args, out)
    wasm = out / "app.wasm"
    _compile([cc, "--target=wasm32-wasi", "-nostdlib", "-Wl,--no-entry",
              "-Wl,--export=app_main", "-Wl,--allow-undefined", str(obj), "-o", str(wasm)], out)
    entries = [{"directory": str(out), "file": str(src), "arguments": args}]
    (out / "compile_commands.json").write_text(json.dumps(entries, indent=1))
    return out, wasm


def native_db(out, cc, registration, extra=(), files=NATIVE_FILES, sources=HERE):
    """Compile the native library with one registration file and record its commands.

    sources is the directory that holds the native and shared directories.
    """
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    for name in [*files, registration]:
        src = sources / "native" / name
        args = [cc, *extra, "-I" + str(ROOT / "core/iwasm/include"),
                "-I" + str(sources / "shared"), "-I" + str(sources / "native"),
                "-c", str(src), "-o", str(out / (name + ".o"))]
        _compile(args, out)
        entries.append({"directory": str(out), "file": str(src), "arguments": args})
    (out / "compile_commands.json").write_text(json.dumps(entries, indent=1))
    return out
