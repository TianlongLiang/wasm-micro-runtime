#!/usr/bin/env python3
"""Check WAMR native registrations and shared C layouts."""
import argparse
import subprocess
import sys

from utils.audit import audit
from utils.report import finding, render, summarize


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    lint = commands.add_parser("lint", help="check native C wrappers against their registrations")
    check = commands.add_parser("check", help="check linked imports against guest and native C")
    for cmd in (lint, check):
        cmd.add_argument("--native-db", default=".", help="host compilation database or build directory")
        cmd.add_argument("--format", choices=["text", "json"], default="text")
    check.add_argument("--wasm", required=True, help="linked wasm32 module")
    check.add_argument("--guest-db", help="guest compilation database or build directory "
                       "(default guest_commands.json beside the native database)")
    args = parser.parse_args(argv)
    try:
        result = audit(args)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError,
            StopIteration, IndexError) as exc:
        result = summarize([finding("unverified", "INPUT", f"{type(exc).__name__}: {exc}")], {})
    render(result, args.format)
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
