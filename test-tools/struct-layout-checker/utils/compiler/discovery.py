"""Discover declarations separately from compiler measurements."""

import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path

from . import ccac, clang, gcc
from .commands import commands, has_line_markers, language
from .llvm import extract
from .identity import record_compiler
from .layouts import PADDING_NAME
from .path_mapping import source_position
from .process import run


def read_imports(path):
    module = extract("wasm", path)
    if module["memory64"]:
        raise ValueError("memory64 is unsupported, expected wasm32")
    return module["imports"]


def _read_unit(command, mode, implementation):
    compiler, source, cwd = command.compiler, command.source, command.cwd
    vendor = mode == "native" and Path(compiler).name.lower() in ("ccac", "ccac.exe")
    identity = record_compiler(command, mode)
    version = (
        ""
        if vendor
        else (
            identity["version"]
            if identity and not identity.get("version_error")
            else run([compiler, "--version"], cwd)
        )
    )
    if vendor or (mode == "native" and re.search(r"\b(ccac|metaware)\b", version, re.I)):
        unit = ccac.discover(command, implementation=implementation)
    elif re.match(r".*\bclang version (18|19|20|21)\.", version):
        unit = clang.discover(
            compiler, command.input_name, command.flags, cwd, mode, implementation=implementation
        )
    elif mode == "native" and "Free Software Foundation" in version and "clang" not in version:
        unit = gcc.discover(
            compiler, command.input_name, command.flags, cwd, implementation=implementation
        )
    else:
        raise ValueError(
            f"{source} requires Clang 18–21, native GCC or ARC ccac for API discovery. "
            "Use layout for other native compilers"
        )
    if mode == "native" and (
        Path(command.input_name).suffix == ".i"
        or language(command.input_name, command.flags) == "cpp-output"
        or has_line_markers(source.read_bytes())
    ):
        unit["feature_macros_lost"] = True
    record_compiler(command, mode, unit["target"])
    unit["_command"] = command
    return unit


def _share_padding_references(units):
    # A wrapper and a helper may include the same header in different
    # files. A reference in either one prevents ignoring that member.
    declarations = {}
    for unit in units:
        for record in unit.get("records", []):
            for field in record["fields"]:
                if PADDING_NAME.fullmatch(field["name"]):
                    key = source_position(unit, field["location"]), field["name"]
                    declarations.setdefault(key, []).append(field)
    for fields in declarations.values():
        if any(field.get("referenced") is not False for field in fields):
            for field in fields:
                field["referenced"] = True


def read_units(database, mode, target=None, path_maps=(), *, implementation=False):
    """Discover C declarations under a single target's build configuration."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        selected = commands(database, target=target, path_maps=path_maps)
        # Each concurrent compiler replay inherits this invocation's timeout.
        jobs = [
            pool.submit(copy_context().run, _read_unit, cmd, mode, implementation)
            for cmd in selected
        ]
        units = [job.result() for job in jobs]
    if len({u["target"] for u in units}) != 1:
        raise ValueError(f"{database} must contain C sources for a single target")
    if implementation:
        _share_padding_references(units)
    return units
