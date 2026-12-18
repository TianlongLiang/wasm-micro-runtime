"""Compile small guest and native libraries and record their build commands."""

import json
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
NATIVE_FILES = ["helper.c", "vision.c", "sensor.c", "log.c"]


def guest_db(out, cc, apps, extra=()):
    """Compile and link one guest. Return its database directory and module."""
    out.mkdir(parents=True, exist_ok=True)
    entries, objects = [], []
    for source in apps:
        src = HERE / "guest/apps" / source
        obj = out / (source + ".o")
        args = [
            cc,
            "--target=wasm32-wasi",
            "-Oz",
            *extra,
            "-I" + str(HERE / "guest/include"),
            "-I" + str(HERE / "shared"),
            "-c",
            str(src),
            "-o",
            str(obj),
        ]
        subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        entries.append({"directory": str(out), "file": str(src), "arguments": args})
        objects.append(str(obj))
    wasm = out / "app.wasm"
    subprocess.run(
        [
            cc,
            "--target=wasm32-wasi",
            "-nostdlib",
            "-Wl,--no-entry",
            "-Wl,--export=app_main",
            "-Wl,--allow-undefined",
            *extra,
            *objects,
            "-o",
            str(wasm),
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    (out / "compile_commands.json").write_text(json.dumps(entries, indent=1))
    return out, wasm


def native_db(out, cc, registration, extra=()):
    """Compile the native C library and record its commands."""
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    for name in NATIVE_FILES + [registration]:
        src = HERE / "native" / name
        args = [
            cc,
            *extra,
            "-I" + str(ROOT / "core/iwasm/include"),
            "-I" + str(HERE / "shared"),
            "-I" + str(HERE / "native"),
            "-c",
            str(src),
            "-o",
            str(out / (name + ".o")),
        ]
        subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        entries.append({"directory": str(out), "file": str(src), "arguments": args})
    (out / "compile_commands.json").write_text(json.dumps(entries, indent=1))
    return out
