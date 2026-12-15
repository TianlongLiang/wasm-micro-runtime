#!/usr/bin/env python3
"""Check WAMR imports, native bindings and shared layouts."""
import argparse
import subprocess
import sys

from audit import audit
from diagnostics import diagnose
from report import finding
from report import render, summarize


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    lint = sub.add_parser("lint", help="check native registrations and wrapper prototypes")
    capture = sub.add_parser("capture", help="record guest evidence at link time")
    check = sub.add_parser("check", help="check linked imports, wrappers and memory")
    source = sub.add_parser("source", help="probe shared headers with two compilers")
    binary = sub.add_parser("binary", help="compare records using DWARF debug info")

    for cmd in (lint, capture, check, source, binary):
        cmd.add_argument("--quiet", action="store_true")
    for cmd in (lint, capture, check):
        cmd.add_argument("--profile", required=True)
        cmd.add_argument("--format", choices=["text", "json"], default="text")
    for cmd in (capture, check, binary):
        cmd.add_argument("--wasm", required=True)
    guards = check.add_mutually_exclusive_group()
    guards.add_argument("--emit-guards", metavar="DIR")
    guards.add_argument("--verify-guards", metavar="DIR")

    for cmd in (source, binary):
        cmd.add_argument("--structs", help="comma-separated record names")
        cmd.add_argument("--verbose", action="store_true")
        cmd.add_argument("--llvm-dwarfdump", help="path to llvm-dwarfdump")
    binary.add_argument("--native", required=True, help="ELF object, library or executable")
    binary.add_argument("--no-filter", action="store_true", help="include common system structs")
    source.add_argument("--source", required=True, nargs="+", help="native C source files")
    source.add_argument("--include-dir", action="append", default=[])
    source.add_argument("--native-cc", required=True)
    source.add_argument("--native-flags", default="")
    source.add_argument("--wasi-sdk", required=True)
    source.add_argument("--wasm-flags", default="")
    return parser.parse_args(argv)


def main(argv=None):
    args = arguments(argv)
    try:
        result = diagnose(args) if args.command in ("source", "binary") else audit(args)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError,
            StopIteration, IndexError, RuntimeError) as exc:
        result = summarize([finding("unverified", "INPUT", f"{type(exc).__name__}: {exc}")], {})
    render(result, getattr(args, "format", "text"), args.quiet)
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
