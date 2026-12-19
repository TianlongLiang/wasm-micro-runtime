"""Run the build compilers and the extractor with a per-invocation timeout."""

import math
import os
import re
import subprocess
from contextlib import contextmanager
from contextvars import ContextVar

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
    return positive_timeout(
        configured if configured is not None else os.environ.get("WAMR_API_TIMEOUT", "120")
    )


@contextmanager
def timeout_scope(seconds):
    token = _TIMEOUT.set(seconds)
    try:
        yield
    finally:
        _TIMEOUT.reset(token)


def run(args, cwd=None, *, probe=False):
    """Run a tool, including drivers that emit errors but return success."""
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=timeout())
    error = r"\berror:" if probe else r"(?:^|: )(?:fatal )?error:"
    if result.returncode or re.search(error, result.stderr, re.M):
        prefix = "compiler probe failed" if probe else f"{args[0]} exited {result.returncode}"
        raise ValueError(f"{prefix}: {result.stderr.strip()}")
    return result.stdout
