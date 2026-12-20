"""Locate the Clang and LLVM extractor and read versioned facts."""

import json
import os
import shutil
from pathlib import Path

from .process import run
from .identity import record_extractor

LOCAL_EXTRACTOR = Path(__file__).resolve().parents[2] / "build/wamr-api-extract"


def extractor():
    program = (
        os.environ.get("WAMR_API_EXTRACTOR") or shutil.which("wamr-api-extract") or LOCAL_EXTRACTOR
    )
    return str(Path(program).resolve())


def extract(mode, path, flags=None, cwd=None):
    program = extractor()
    record_extractor(program)
    args = [program, mode, str(Path(path).resolve())]
    if flags is not None:
        args += ["--", *flags]
    result = json.loads(run(args, cwd))
    if not isinstance(result, dict) or result.get("version") != 1:
        raise ValueError("incompatible extractor version")
    return result
