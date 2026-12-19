"""Read trusted C build commands for discovery and compile-only measurements."""

import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from .path_mapping import map_paths, parse_mappings


@dataclass
class Command:
    compiler: str
    source: Path
    flags: list
    cwd: Path
    input_name: str = ""

    def __post_init__(self):
        # source is the canonical identity for selection and deduplication.
        # The compiler sees the input argument, including ./ and symlinks.
        if not self.input_name:
            self.input_name = str(self.source)


# Output switches are safe to strip. Refuse driver options whose side
# effects or hidden arguments cannot be isolated in the probe directory.
_DEPENDENCY_PATHS = ("-MT", "-MF", "-MQ", "-MJ")
_OUTPUT_PATHS = (
    *_DEPENDENCY_PATHS,
    "-o",
    "--output",
    "-serialize-diagnostics",
    "-gen-cdb-fragment-path",
)
_OUTPUT_FLAGS = {
    "-MD",
    "-MMD",
    "-MP",
    "-P",
    "-c",
    "-S",
    "-fsyntax-only",
    "-fstack-usage",
    "-fcallgraph-info",
    "-gsplit-dwarf",
    "--coverage",
    "-fprofile-arcs",
    "-ftest-coverage",
}
_OUTPUT_PREFIXES = (
    *_DEPENDENCY_PATHS,
    "--output=",
    "-fcallgraph-info=",
    "-gsplit-dwarf=",
    "-fproc-stat-report",
)
_UNSUPPORTED_FLAGS = {"-M", "-MM", "-E", "--", "-Xpreprocessor", "-Xassembler"}
_UNSUPPORTED_PREFIXES = (
    "@",
    "-Wp,",
    "-fplugin",
    "-fpass-plugin",
    "-save-temps",
    "-fdump-",
    "-ftime-trace",
    "-foptimization-record-file",
    "-fdiagnostics-file",
    "-fprofile-note",
    "-Xclang",
    "-Wa,",
    "-aux-info",
    "-dumpdir",
    "-dumpbase",
    "-fopt-info",
    "-fsave-optimization-record",
    "--serialize-diagnostics",
    "-dependency-file",
    "-fmodules-cache-path",
    "-fdiagnostics-format=",
    "-fprofile-generate",
    "-fdiagnostics-add-output",
    "-fdiagnostics-set-output",
)


def _operand(args, option):
    value = next(args, None)
    if value is None:
        raise ValueError(f"missing argument to {option}")
    return value


def _flags(args, source, cwd, output=None):
    """Preserve the command's input spelling and semantics without overwriting build outputs."""
    flags = []
    explicit_output = any(a in ("-o", "--output") or a.startswith("--output=") for a in args)
    args = iter(args)
    seen = None
    for arg in args:
        if arg in _OUTPUT_PATHS:
            _operand(args, arg)
        elif arg in _OUTPUT_FLAGS or arg.startswith(_OUTPUT_PREFIXES):
            continue
        elif re.fullmatch(r"--?save-(?:stats|temps)(?:=.*)?", arg):
            continue
        elif seen and arg.startswith("-x"):
            # Later language switches did not apply to the recorded input.
            if arg == "-x":
                _operand(args, arg)
        elif arg in ("-include", "-imacros", "-include-pch", "-D", "-U"):
            # An option operand can itself be a C filename.
            flags.extend((arg, _operand(args, arg)))
        elif arg.startswith("-o") and not explicit_output:
            # Avoid silently discarding vendor options that begin with -o.
            if arg[2:] != output and not arg.endswith((".o", ".obj")):
                raise ValueError(f"ambiguous output option {arg}, use -o FILE")
        elif arg in _UNSUPPORTED_FLAGS or arg.startswith(_UNSUPPORTED_PREFIXES):
            raise ValueError(f"cannot replay compiler option {arg}")
        elif not arg.startswith("-") and (cwd / arg).resolve() == source:
            if seen:
                raise ValueError(f"multiple inputs in compile command for {source}")
            seen = arg
        elif not arg.startswith("-") and language(Path(arg), ()):
            raise ValueError(f"multiple inputs in compile command for {source}")
        else:
            flags.append(arg)
    if not seen:
        raise ValueError(f"{source} missing from its compile command")
    return flags, seen


def language(source, args, cwd=None):
    """Recognize C and already preprocessed C, respecting explicit -x."""
    explicit = None
    options = iter(args)
    for arg in options:
        if cwd is not None and not arg.startswith("-") and (cwd / arg).resolve() == source:
            source = Path(arg)
            break
        if arg == "-x":
            explicit = _operand(options, arg)
        elif arg.startswith("-x"):
            explicit = arg[2:]
    if explicit and explicit != "none":
        return explicit
    suffix = Path(source).suffix
    if suffix in (".cpp", ".cxx", ".C", ".cc", ".ii", ".c++", ".CPP"):
        return "c++"
    return {".c": "c", ".i": "cpp-output"}.get(suffix)


def has_line_markers(contents):
    return re.search(rb'^[ \t]*#[ \t]*(?:line[ \t]+)?[0-9]+[ \t]+"', contents, re.M) is not None


def _matches_target(target, entry, args):
    output = entry.get("output")
    if not output:
        options = iter(args)
        for arg in options:
            if arg in ("-o", "--output"):
                output = _operand(options, arg)
            elif arg.startswith("--output="):
                output = arg.partition("=")[2]
            elif arg.startswith("-o") and arg.endswith((".o", ".obj")):
                output = arg[2:]
    parts = Path((output or "").replace("\\", "/")).parts
    return any(a == "CMakeFiles" and b == target + ".dir" for a, b in zip(parts, parts[1:]))


def _entries(path):
    """Validate the JSON boundary before mapping paths or parsing compiler options."""
    entries = json.loads(path.read_text())
    if not isinstance(entries, list):
        raise ValueError(f"{path} must contain an array of compile commands")
    for number, entry in enumerate(entries, 1):
        where = f"{path} entry {number}"
        if not isinstance(entry, dict):
            raise ValueError(f"{where} must be an object")
        for key in ("directory", "file"):
            if not isinstance(entry.get(key), str):
                raise ValueError(f"{where} needs a string {key}")
        if "output" in entry and not isinstance(entry["output"], str):
            raise ValueError(f"{where} needs a string output")
        args = entry.get("arguments")
        if args:
            if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
                raise ValueError(f"{where} needs an array of string arguments")
        elif not isinstance(entry.get("command"), str):
            raise ValueError(f"{where} needs arguments or a command string")
        yield entry


def commands(database, selected=None, target=None, path_maps=()):
    path = Path(database)
    if path.is_dir():
        path /= "compile_commands.json"
    result = {}
    mappings = parse_mappings(path_maps)
    for entry in _entries(path):
        if mappings:
            entry = map_paths(entry, mappings)
        cwd = Path(entry["directory"])
        source = (cwd / entry["file"]).resolve()
        if selected and source != Path(selected).resolve():
            continue
        compiler, *args = entry.get("arguments") or shlex.split(entry["command"])
        if target and not _matches_target(target, entry, args):
            continue
        lang = language(source, args, cwd)
        if lang and "++" in lang:
            raise ValueError(f"C++ source not checked: {source}. Select a C build target")
        if lang not in ("c", "cpp-output"):
            continue
        if not cwd.is_absolute() or source in result:
            raise ValueError(f"{source} requires an absolute directory and one command")
        flags, input_name = _flags(args, source, cwd, entry.get("output"))
        result[source] = Command(compiler, source, flags, cwd, input_name)
    if not result:
        raise ValueError(f"no C command for {selected or target or path}")
    return list(result.values())
