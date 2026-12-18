#!/usr/bin/env python3
"""Build the dummy SDK and verify the checker's expected reports without target execution."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from utils.build import HERE
from utils.scenarios import run_scenarios


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wasi-cc", default="/opt/wasi-sdk/bin/clang")
    parser.add_argument("--native-cc", default=shutil.which("clang") or "clang")
    parser.add_argument(
        "--ccac",
        default=os.environ.get("CCAC"),
        help="optional MetaWare ccac for layout and table registration checks",
    )
    parser.add_argument(
        "--build",
        type=Path,
        default=HERE / "build",
        help="build directory, reused without deleting existing files",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("-v", "--verbose", action="store_true")
    options = parser.parse_args(argv)
    try:
        scenarios = run_scenarios(
            options.build.resolve(), options.wasi_cc, options.native_cc, options.ccac
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(
                error.stderr.decode() if isinstance(error.stderr, bytes) else error.stderr,
                file=sys.stderr,
            )
        return 2
    if options.format == "json":
        print(json.dumps(scenarios, indent=2))
    else:
        for scenario in scenarios:
            state = "PASS" if scenario["ok"] else "FAIL"
            print(f"{state} {scenario['name']} (checker exit {scenario['report']['exit_code']})")
            for error in scenario["errors"]:
                print(" ", error)
            if options.verbose or not scenario["ok"]:
                print(json.dumps(scenario["report"], indent=2))
    return int(any(not scenario["ok"] for scenario in scenarios))


if __name__ == "__main__":
    sys.exit(main())
