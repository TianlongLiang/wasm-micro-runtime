"""Record the compilers actually selected for one checker invocation."""

import hashlib
import os
import shutil
import subprocess
from copy import deepcopy
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Lock

from .process import timeout

_ACTIVE = ContextVar("wamr_api_compiler_identity", default=None)


@contextmanager
def identity_scope():
    """Workers inherit one synchronized recorder, with no persistent cache."""
    token = _ACTIVE.set(({"native": {}, "guest": {}}, {}, Lock(), {}))
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def _executable(command):
    program = os.fspath(command.compiler)
    if "/" in program or "\\" in program:
        return os.path.abspath(command.cwd / program)
    found = shutil.which(program)
    return os.path.abspath(found) if found else program


def record_compiler(command, side, target=None):
    """Return identity when recording is active, including unavailable versions."""
    active = _ACTIVE.get()
    if active is None:
        return None
    sides, versions, lock, _ = active
    if side not in sides:
        raise ValueError(f"unknown compiler side {side}")
    executable = _executable(command)
    recorded = getattr(command, "recorded_compiler", "") or os.fspath(command.compiler)
    key = (recorded, command.compiler, executable)
    with lock:
        # Include cwd for relative drivers. The executable identity then
        # safely shares a version query across files and selected targets.
        if executable not in versions:
            try:
                result = subprocess.run(
                    [command.compiler, "--version"],
                    cwd=command.cwd,
                    capture_output=True,
                    text=True,
                    timeout=timeout(),
                )
                version = "\n".join(
                    part.strip() for part in (result.stdout, result.stderr) if part.strip()
                )
                error = (
                    None
                    if result.returncode == 0 and version
                    else (
                        f"version query exited {result.returncode}"
                        if result.returncode
                        else "version query produced no output"
                    )
                )
            except (OSError, subprocess.SubprocessError) as exc:
                version, error = "", f"{type(exc).__name__}: {exc}"
            versions[executable] = (version, error)
        version, error = versions[executable]
        identity = sides[side].setdefault(
            key,
            dict(
                recorded_executable=recorded,
                executable=executable,
                version=version or None,
                targets=[],
                mapped=recorded != command.compiler,
                resolved_executable=str(Path(executable).resolve()),
            ),
        )
        if error:
            identity["version_error"] = error
        if target:
            targets = identity["targets"]
            if target not in targets:
                targets.append(target)
                targets.sort()
        return deepcopy(identity)


def compiler_identities():
    """Return a deterministic JSON view without exposing mutable recorder state."""
    active = _ACTIVE.get()
    if active is None:
        return {"native": [], "guest": []}
    sides, _, lock, _ = active
    with lock:
        return {
            side: [deepcopy(records[key]) for key in sorted(records)]
            for side, records in sides.items()
        }


def record_extractor(program):
    """Record the content of an extractor selected for actual execution."""
    active = _ACTIVE.get()
    if active is None:
        return
    _, _, lock, extractors = active
    path = str(Path(program).resolve())
    with lock:
        if path in extractors:
            return
        identity = dict(executable=path)
        try:
            identity["build"] = "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError as exc:
            identity["build_error"] = f"{type(exc).__name__}: {exc}"
        extractors[path] = identity


def toolchain_identity():
    """Identify implementation content without invoking any external process."""
    root = Path(__file__).resolve().parents[2]
    digest = hashlib.sha256()
    checker = {}
    try:
        sources = [root / "main.py", *sorted((root / "utils").rglob("*.py"))]
        for source in sources:
            digest.update(source.relative_to(root).as_posix().encode() + b"\0")
            data = source.read_bytes()
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
        checker["version"] = "sha256:" + digest.hexdigest()
        checker["version_kind"] = "source-sha256"
    except OSError as exc:
        checker["version_error"] = f"{type(exc).__name__}: {exc}"
    active = _ACTIVE.get()
    extractors = []
    if active is not None:
        _, _, lock, records = active
        with lock:
            extractors = [deepcopy(records[key]) for key in sorted(records)]
    return dict(checker=checker, extractors=extractors)
