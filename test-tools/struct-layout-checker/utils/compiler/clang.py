"""Replay Clang commands for C declaration and registration discovery."""
import os
import re

from .llvm import extract, run


def discover(compiler, source, flags, cwd, mode):
    # These code generation options can be unsupported by the analyzer.
    flags = [f for f in flags if f not in ("-mindirect-branch-register", "-fno-plt")]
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
