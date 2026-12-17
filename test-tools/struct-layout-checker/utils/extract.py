"""Replay C compiler commands and communicate with the LLVM helper."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

from .paths import TOOL_DIR


def run(args, cwd=None):
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=120)
    if result.returncode:
        raise ValueError(f"{args[0]} exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def extractor():
    program = (os.environ.get("WAMR_API_EXTRACTOR") or shutil.which("wamr-api-extract")
               or TOOL_DIR / "build/extractor/wamr-api-extract")
    return str(Path(program).resolve())


def extract(mode, path, flags=None, cwd=None):
    args = [extractor(), mode, str(Path(path).resolve())]
    if flags is not None:
        args += ["--", *flags]
    result = json.loads(run(args, cwd))
    if result["version"] != 1:
        raise ValueError("incompatible extractor version")
    return result


def read_imports(path):
    module = extract("wasm", path)
    if module["memory64"]:
        raise ValueError("memory64 is unsupported, expected wasm32")
    return module["imports"]


def _flags(args, source, cwd):
    """Keep preprocessing and ABI flags, drop code generation and output paths."""
    flags = []
    args = iter(args)
    for arg in args:
        if arg in ("-o", "-MT", "-MF", "-MQ"):
            next(args)
        elif arg in ("-MD", "-MMD", "-MP", "-c", "-S", "-fsyntax-only",
                     "-mindirect-branch-register", "-fno-plt"):
            continue
        elif arg.startswith(("@", "-Wp,", "-fplugin", "-fpass-plugin")) or arg == "-Xclang":
            raise ValueError(f"cannot replay compiler option {arg}")
        elif arg.startswith("-") or (cwd / arg).resolve() != source:
            flags.append(arg)
    return flags


def _read_unit(entry, source, mode):
    cwd = Path(entry["directory"])
    compiler, *args = entry.get("arguments") or shlex.split(entry["command"])
    flags = _flags(args, source, cwd)
    version = run([compiler, "--version"], cwd).splitlines()[0]
    if not re.search(r"\bclang version (18|19|20|21)\.", version):
        raise ValueError(f"{source} requires Clang 18–21, got {version}")
    target = run([compiler, *flags, "-print-effective-triple"], cwd).strip()
    if mode == "guest" and not target.startswith("wasm32"):
        raise ValueError(f"{source} must target wasm32, got {target}")
    if mode == "native" and target.startswith("wasm"):
        raise ValueError(f"{source} must target the native host")
    if not any(f in ("-target", "--target") or f.startswith("--target=") for f in flags):
        flags.insert(0, "--target=" + target)
    if mode == "guest" and any(f.startswith("-resource-dir") for f in flags):
        # Newer SDK stdint.h needs integer macros absent from Clang 18/19.
        macros = run([compiler, *flags, "-dM", "-E", "-x", "c", os.devnull], cwd)
        for line in macros.splitlines():
            if re.match(r"^#define __U?INT(8|16|32|64)_C\(", line):
                _, name, body = line.split(maxsplit=2)
                flags.append(f"-D{name}={body}")
    unit = extract(mode, source, flags, cwd)
    if unit["target"] != target:
        raise ValueError(f"{source} compiler target {target} differs from replay {unit['target']}")
    return unit


def read_units(database, mode):
    """Read one trusted Clang command per C source, for one target."""
    path = Path(database)
    if path.is_dir():
        path /= "compile_commands.json"
    commands = {}
    for entry in json.loads(path.read_text()):
        cwd = Path(entry["directory"])
        source = (cwd / entry["file"]).resolve()
        if source.suffix != ".c":
            continue
        if not cwd.is_absolute() or source in commands:
            raise ValueError(f"{source} requires an absolute directory and one command")
        commands[source] = entry
    with ThreadPoolExecutor(max_workers=4) as pool:
        units = list(pool.map(lambda s: _read_unit(commands[s], s, mode), commands))
    if len({u["target"] for u in units}) != 1:
        raise ValueError(f"{path} must contain C sources for a single target")
    return units
