"""Invoke the LLVM helper and reject incomplete compiler output."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess

LOCAL_EXTRACTOR = Path(__file__).resolve().parents[2] / "build/wamr-api-extract"


_TIMEOUT = ContextVar("wamr_api_timeout", default=None)


def positive_timeout(value):
    """Validate the per-process time limit in seconds."""
    try:
        seconds = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("timeout must be a positive finite number of seconds") from exc
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("timeout must be a positive finite number of seconds")
    return seconds


def timeout():
    """Return the invocation override or the configured process time limit."""
    configured = _TIMEOUT.get()
    return positive_timeout(configured if configured is not None else
                            os.environ.get("WAMR_API_TIMEOUT", "120"))


@contextmanager
def timeout_scope(seconds):
    token = _TIMEOUT.set(seconds)
    try:
        yield
    finally:
        _TIMEOUT.reset(token)


def run(args, cwd=None):
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=timeout())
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
