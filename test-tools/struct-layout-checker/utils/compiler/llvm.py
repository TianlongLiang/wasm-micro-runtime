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


def extract(mode, path, flags=None, cwd=None, *, implementation=False):
    program = extractor()
    record_extractor(program)
    if not implementation and mode in ("native", "guest"):
        mode += "-declarations"
    args = [program, mode, str(Path(path).resolve())]
    if flags is not None:
        args += ["--", *flags]
    try:
        result = json.loads(run(args, cwd))
    except ValueError as exc:
        if mode.endswith("-declarations") and "unknown mode" in str(exc):
            raise ValueError("Rebuild wamr-api-extract for declaration-only analysis") from exc
        raise
    if not isinstance(result, dict) or result.get("version") != 1:
        raise ValueError("incompatible extractor version")
    if mode != "wasm":
        if result.get("implementation_analysis") is not implementation:
            raise ValueError("Rebuild wamr-api-extract for the requested analysis scope")
    return result
