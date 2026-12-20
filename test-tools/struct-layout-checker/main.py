#!/usr/bin/env python3
"""Check WAMR native registrations and shared C layouts."""

import argparse
import sys

from utils.audit import run
from utils.compiler.process import positive_timeout
from utils.reporting.render import render


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    lint = commands.add_parser("lint", help="check native C wrappers against their registrations")
    check = commands.add_parser("check", help="check linked imports against guest and native C")
    check.add_argument(
        "--implementation",
        action="store_true",
        help="run the separate implementation-aware check, including native wrapper uses "
        "(default: declared interface only)",
    )
    check.add_argument(
        "--check-scalar-enums",
        action="store_true",
        help="also compare values when both sides declare an enum parameter or result",
    )
    layout = commands.add_parser(
        "layout", help="measure shared records without native API discovery"
    )
    layout.add_argument(
        "--native-source",
        action="append",
        metavar="[TYPE=]FILE",
        help="native C source, optionally scoped to a named record (repeatable)",
    )
    layout.add_argument(
        "--shared-header",
        action="append",
        default=[],
        metavar="HEADER",
        help="also probe named records defined in this guest header (repeatable)",
    )
    for cmd in (lint, check):
        cmd.add_argument(
            "--registration-statements",
            metavar="FILE",
            help="reviewed module and table statements for unresolved registration calls",
        )
    for cmd in (lint, check, layout):
        cmd.add_argument(
            "--native-db", default=".", help="host compilation database or build directory"
        )
        cmd.add_argument("--native-target", help="restrict the host database to one CMake target")
        cmd.add_argument(
            "--native-path-map",
            action="append",
            default=[],
            metavar="FROM=TO",
            help="translate a native build path or compiler for local replay (repeatable)",
        )
        for action in ("keep", "drop"):
            cmd.add_argument(
                "--replay-" + action,
                action="append",
                default=[],
                metavar="OPTION",
                help=action + " an exact compiler option before built-in replay filtering "
                "(repeatable, use --replay-" + action + "=-OPTION)",
            )
        cmd.add_argument(
            "--baseline",
            metavar="FILE",
            help="gate new or changed findings against a saved JSON report",
        )
        cmd.add_argument(
            "--strict-toolchain",
            action="store_true",
            help="fail when baseline toolchain versions differ or metadata is unavailable (requires --baseline)",
        )
        cmd.add_argument("--format", choices=["text", "json"], default="text")
        cmd.add_argument(
            "--waivers", metavar="FILE", help="reviewed exceptions for exact import findings"
        )
        cmd.add_argument(
            "--timeout",
            type=positive_timeout,
            metavar="SECONDS",
            help="time limit per compiler or extractor process (default WAMR_API_TIMEOUT or 120)",
        )
    for cmd in (check, layout):
        cmd.add_argument(
            "--wasm",
            required=True,
            action="append",
            help="linked wasm32 module (repeatable for check)",
        )
        cmd.add_argument(
            "--guest-target", action="append", help="CMake target paired with --wasm in order"
        )
        cmd.add_argument(
            "--guest-db",
            help="guest compilation database or build directory "
            "(default guest_commands.json beside the native database)",
        )
    args = parser.parse_args(argv)
    result = run(args)
    render(result, args.format)
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
