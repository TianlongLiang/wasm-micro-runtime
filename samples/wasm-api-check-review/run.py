#!/usr/bin/env python3
"""Reproduce the checker review items with a dummy SDK, without running app code."""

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
    parser.add_argument("--ccac", default=os.environ.get("CCAC"),
                        help="optional MetaWare ccac for the ARC scenarios")
    parser.add_argument("--build", type=Path, default=HERE / "build",
                        help="build directory, reused without deleting existing files")
    sets = parser.add_mutually_exclusive_group()
    sets.add_argument("--followup", action="store_true",
                      help="run the scenarios of the follow-up review")
    sets.add_argument("--third", action="store_true",
                      help="run the scenarios of the third review")
    sets.add_argument("--fourth", action="store_true",
                      help="run the scenarios of the fourth review")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="print the full checker reports")
    options = parser.parse_args(argv)
    try:
        results, reports = run_scenarios(options.build.resolve(), options.wasi_cc,
                                         options.native_cc, options.ccac, options.followup,
                                         options.third, options.fourth)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr, file=sys.stderr)
        return 2
    for result in results:
        print(f"{result['state']:<10} {result['id']:<11} {result['title']}")
        if result["state"] == "CHANGED" or options.verbose:
            print("           observed:", json.dumps(result["observed"]))
    if options.verbose:
        print(json.dumps(reports, indent=2))
    # FIXED, OK and SKIPPED are expected outcomes as the checker improves.
    return int(any(r["state"] == "CHANGED" for r in results))


if __name__ == "__main__":
    sys.exit(main())
