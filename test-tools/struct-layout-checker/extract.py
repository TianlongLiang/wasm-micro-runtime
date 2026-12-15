"""Replay selected compiler commands and communicate with the LLVM helper."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess

from profile_io import read_json


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(args, cwd=None):
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=120)
    if result.returncode:
        raise ValueError(f"{args[0]} exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def extract(mode, path, flags=None, cwd=None):
    program = (os.environ.get("WAMR_API_EXTRACTOR") or shutil.which("wamr-api-extract")
               or Path(__file__).resolve().parent / "build/extractor/wamr-api-extract")
    args = [str(Path(program).resolve()), mode, str(Path(path).resolve())]
    if flags is not None:
        args += ["--", *flags]
    result = json.loads(run(args, cwd))
    if result["version"] != 1:
        raise ValueError("incompatible extractor version")
    return result


def read_imports(path):
    facts = extract("wasm", path)
    if facts["memory64"]:
        raise ValueError("memory64 module needs a supported ABI profile")
    return facts["imports"]


def selected_commands(build):
    database = read_json(build["database"])
    for source in build["sources"]:
        candidates = [c for c in database if str((Path(c["directory"]) / c["file"]).resolve()) == source
                      and ("output" not in build or c.get("output") == build["output"])]
        if len(candidates) != 1:
            raise ValueError(f"{source}: expected one compile command, found {len(candidates)}")
        entry = candidates[0]
        cwd = Path(entry["directory"])
        args = entry.get("arguments") or shlex.split(entry["command"])
        compiler = args[0]
        if not cwd.is_absolute() or not shutil.which(compiler if "/" not in compiler else cwd / compiler):
            raise ValueError(f"{source}: bad directory or compiler {compiler}")
        flags = []
        removed = []
        it = iter(args[1:])
        for arg in it:
            if arg in ("-o", "-MT", "-MF", "-MQ"):
                next(it)
            elif arg in ("-MD", "-MMD", "-MP", "-c", "-S", "-fsyntax-only"):
                continue
            elif arg in ("-mindirect-branch-register", "-fno-plt"):
                removed.append(arg)
            elif arg.startswith(("@", "-Wp,", "-fplugin", "-fpass-plugin")) or arg == "-Xclang":
                raise ValueError(f"expand compiler arguments before replay: {arg}")
            elif arg in ("-target", "--target"):
                target = next(it)
                if target != build["target"]:
                    raise ValueError("conflicting target")
                flags.extend([arg, target])
            elif arg.startswith("--target="):
                if arg.split("=", 1)[1] != build["target"]:
                    raise ValueError("conflicting target")
                flags.append(arg)
            elif arg.startswith("-") or str((cwd / arg).resolve()) != source:
                flags.append(arg)
        yield {"directory": str(cwd), "compiler": compiler, "flags": flags, "source": source,
               "target": build["target"], "removed": removed}


def read_units(build, mode):
    units = []
    for cmd in selected_commands(build):
        source = cmd["source"]
        flags = cmd["flags"]
        if not any(f in ("-target", "--target") or f.startswith("--target=") for f in flags):
            flags = ["--target=" + cmd["target"], *flags]
        facts = extract(mode, source, flags, cmd["directory"])
        facts.update(source=source, command=cmd)
        if mode == "guest" and not facts["target"].startswith("wasm32"):
            raise ValueError("guest compile command must target wasm32")
        units.append(facts)
    return units


def read_native(profile):
    return read_units(profile["native"], "native")


def build_identity(unit, files=None):
    """Check the effective compiler target and record inputs used for AST replay."""
    cmd = unit["command"]
    version = run([cmd["compiler"], "--version"], cmd["directory"]).splitlines()[0]
    if not re.search(r"\bclang version 21\.", version):
        raise ValueError(f"{cmd['source']}: cannot confirm ABI with {version}, need Clang 21")
    actual = run([cmd["compiler"], *cmd["flags"], "-print-effective-triple"],
                 cmd["directory"]).strip()
    if actual != unit["target"]:
        raise ValueError(f"{cmd['source']}: compiler target {actual} differs from replay {unit['target']}")
    hashes = []
    paths = {(Path(cmd["directory"]) / name).resolve()
             for name in [unit["source"], *unit["dependencies"]]}
    for path in paths:
        checksum = digest(path)
        hashes.append([os.path.relpath(path, cmd["directory"]), checksum])
        if files is not None:
            files[str(path)] = checksum
    hashes.sort()
    return {"command": cmd, "target": actual, "compiler": version,
            "extractor": unit["clang_version"], "features": unit.get("feature_macros", {}),
            "inputs_sha256": hashlib.sha256(json.dumps(hashes).encode()).hexdigest()}


def read_guest(profile, wasm, capture=False):
    """Bind source facts to a linked artifact produced by the same trusted build."""
    build = profile.get("guest")
    if capture and (not build or "schema" in build):
        raise ValueError("capture requires guest compile commands")
    if not build:
        return []
    if "schema" in build:
        schema = read_json(build["schema"])
        if schema["version"] != 1 or schema["sha256"] != digest(wasm):
            raise ValueError("stale or incompatible guest schema")
        if schema["endian"] != "little" or not all(isinstance(schema[k], list)
                                                    for k in ("records", "functions", "guest_declarations")):
            raise ValueError("invalid wasm32 guest schema")
        if len({r["id"] for r in schema["records"]}) != len(schema["records"]):
            raise ValueError("duplicate record in guest schema")
        schema["build"] = {"schema_sha256": digest(build["schema"])}
        return [schema]
    units = read_units(build, "guest")
    files = {}
    for unit in units:
        unit["build"] = build_identity(unit, files)
    actual = {"version": 1, "sha256": digest(wasm), "files": files,
              "commands": [u["build"] for u in units]}
    path = Path(str(wasm) + ".api.json")
    if capture:
        path.write_text(json.dumps(actual, sort_keys=True, indent=2) + "\n")
    elif read_json(path) != actual:
        raise ValueError("stale guest evidence: rebuild and capture the linked guest")
    return units
