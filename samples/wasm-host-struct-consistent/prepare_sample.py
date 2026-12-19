#!/usr/bin/env python3
"""Build the WAMR layout sample and record its C compilation commands."""

import argparse
import os

from utils.build import prepare_sample


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default="clang", help="native C compiler (default: clang)")
    parser.add_argument(
        "--short-enums",
        action="store_true",
        help="use short native enums to demonstrate a layout mismatch",
    )
    parser.add_argument(
        "--wasi-sdk",
        default=os.environ.get("WASI_SDK_PATH", "/opt/wasi-sdk"),
        help="path to the WASI SDK (defaults to WASI_SDK_PATH or /opt/wasi-sdk)",
    )
    args = parser.parse_args(argv)
    prepare_sample(args.wasi_sdk, compiler=args.cc, short_enums=args.short_enums)


if __name__ == "__main__":
    main()
