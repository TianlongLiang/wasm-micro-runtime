"""Invoke the LLVM helper and reject incomplete compiler output."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

LOCAL_EXTRACTOR = Path(__file__).resolve().parents[2] / "build/wamr-api-extract"


def run(args, cwd=None):
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=120)
    if result.returncode or re.search(r"(?:^|: )(?:fatal )?error:", result.stderr, re.M):
        raise ValueError(f"{args[0]} exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def extractor():
    program = (os.environ.get("WAMR_API_EXTRACTOR") or shutil.which("wamr-api-extract")
               or LOCAL_EXTRACTOR)
    return str(Path(program).resolve())


def extract(mode, path, flags=None, cwd=None):
    args = [extractor(), mode, str(Path(path).resolve())]
    if flags is not None:
        args += ["--", *flags]
    result = json.loads(run(args, cwd))
    if result["version"] != 1:
        raise ValueError("incompatible extractor version")
    return result
