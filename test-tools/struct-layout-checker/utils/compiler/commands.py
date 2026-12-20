"""Read trusted C build commands for discovery and compile-only measurements."""

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from .path_mapping import command_arguments, map_paths, parse_mappings

_REPLAY = ContextVar("wamr_api_replay", default=(frozenset(), frozenset()))


@contextmanager
def replay_scope(keep=(), drop=()):
    keep, drop = frozenset(keep), frozenset(drop)
    if keep & drop:
        raise ValueError("an option cannot occur in both --replay-keep and --replay-drop")
    if any(not value.startswith("-") or value == "-" for value in keep | drop):
        raise ValueError("--replay-keep and --replay-drop require complete compiler options")
    for option in keep:
        if _replay_owned(option):
            raise ValueError(
                f"--replay-keep cannot preserve checker-owned output or compilation option {option}"
            )
    token = _REPLAY.set((keep, drop))
    try:
        yield
    finally:
        _REPLAY.reset(token)


def _replay_owned(option):
    # Direct and preprocessor-forwarded dependency requests can still
    # overwrite files during preprocessing, even in a compile-only replay.
    if option.startswith("-Wp,"):
        return any(_replay_owned(token) for token in option[4:].split(","))
    return (
        option in _OUTPUT_PATHS
        or option in _OUTPUT_FLAGS
        or option in {"-M", "-MM", "-E", "-MG"}
        or option.startswith(
            (
                "-o",
                *_OUTPUT_PREFIXES,
                "-dependency-file",
                "-serialize-diagnostics",
                "--serialize-diagnostics",
                "-gen-cdb-fragment-path",
            )
        )
    )


def _override(option):
    keep, drop = _REPLAY.get()
    return "keep" if option in keep else "drop" if option in drop else None


def _unsupported(option):
    return ValueError(
        f"cannot replay compiler option {option}. Review this option and use "
        f"--replay-drop={option} to omit it or --replay-keep={option} to preserve it"
    )


@dataclass
class Command:
    compiler: str
    source: Path
    flags: list
    cwd: Path
    input_name: str = ""
    replay_keep: tuple = ()
    recorded_compiler: str = ""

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
    "--write-dependencies",
    "--write-user-dependencies",
    "--user-dependencies",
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
    "-ftime-trace",
    "-fprofile-generate",
    "-fprofile-instr-generate",
)
_UNSUPPORTED_FLAGS = {"-M", "-MM", "-E", "--", "-Xpreprocessor", "-Xassembler"}
_UNSUPPORTED_PREFIXES = (
    "@",
    "-fplugin",
    "-fpass-plugin",
    "-save-temps",
    "-fdump-",
    "-foptimization-record-file",
    "-fdiagnostics-file",
    "-fprofile-note",
    "-Xclang",
    "-aux-info",
    "-dumpdir",
    "-dumpbase",
    "-fopt-info",
    "-fsave-optimization-record",
    "--serialize-diagnostics",
    "-dependency-file",
    "-fmodules-cache-path",
    "-fdiagnostics-format=",
    "-fdiagnostics-add-output",
    "-fdiagnostics-set-output",
)


def ccac_flags(flags, keep=()):
    """Preserve vendor target options while containing known side outputs."""
    result = []
    for flag in flags:
        override = "keep" if flag in keep else _override(flag)
        if override == "drop":
            continue
        if override == "keep":
            result.append(flag)
            continue
        if flag in ("-Humake", "-Hmake") or flag.startswith(("-Hdepend=", "-Hmakeof=")):
            continue
        if any(
            flag == name or flag.startswith(name + "=")
            for name in ("-Hkeepasm", "-Hkeeptmp", "-Hbatch", "-Hbatchnotmp", "-Hnoobj")
        ):
            raise _unsupported(flag)
        if flag == "-flto" or flag.startswith("-flto="):
            raise ValueError("ccac LTO preprocessing is unsupported for compiler discovery")
        result.append(flag)
    return result


def _preprocessor_flags(arg):
    """Expand only preprocessor switches whose operands we can isolate."""
    tokens = iter(arg[4:].split(","))
    result = []
    for token in tokens:
        if token in ("-MD", "-MMD", "-MF", "-MT", "-MQ"):
            _operand(tokens, token)
        elif token in ("-MP", "-MG"):
            continue
        elif token in ("-D", "-U", "-I"):
            value = _operand(tokens, token)
            # Splitting a forwarded switch exposes a new driver argument.
            if not value or value.startswith("@"):
                raise _unsupported(arg)
            result.extend((token, value))
        elif token.startswith(("-D", "-U", "-I")) and len(token) > 2:
            result.append(token)
        else:
            raise _unsupported(arg)
    return result


def _assembler_flags(arg):
    # These switches affect assembly diagnostics or generated instructions only.
    # In particular, do not accept -a listings, --MD or response files.
    allowed = {
        "--fatal-warnings",
        "--no-warn",
        "--warn",
        "--noexecstack",
        "--execstack",
        "--compress-debug-sections",
        "--nocompress-debug-sections",
        "-mrelax-relocations=yes",
        "-mrelax-relocations=no",
    }
    tokens = iter(arg[4:].split(","))
    for token in tokens:
        if token in allowed or re.fullmatch(r"--gdwarf-[2-5]", token):
            continue
        if token.startswith("-I") and len(token) > 2:
            continue
        if token == "--defsym":
            definition = _operand(tokens, token)
            if re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*=(?:-?[0-9]+|0x[0-9a-fA-F]+)", definition):
                continue
        raise _unsupported(arg)


def _operand(args, option):
    value = next(args, None)
    if value is None:
        raise ValueError(f"missing argument to {option}")
    return value


def _flags(args, source, cwd, output=None, overrides=None):
    """Preserve the command's input spelling and semantics without overwriting build outputs."""
    flags = []
    explicit_output = any(a in ("-o", "--output") or a.startswith("--output=") for a in args)
    args = iter(args)
    seen = None
    for arg in args:
        override = (overrides or {}).get(arg) or _override(arg)
        if override:
            # Known paired switches consume their operand as one option.
            paired = arg in (
                *_OUTPUT_PATHS,
                "-include",
                "-imacros",
                "-include-pch",
                "-D",
                "-U",
                "-I",
                "-isystem",
                "-iquote",
                "-idirafter",
                "-isysroot",
                "--sysroot",
                "-B",
                "-x",
                "-Xassembler",
                "-Xpreprocessor",
            )
            value = _operand(args, arg) if paired else None
            if override == "keep":
                flags.append(arg)
                if value is not None:
                    flags.append(value)
            continue
        if arg in _OUTPUT_PATHS:
            _operand(args, arg)
        elif arg in _OUTPUT_FLAGS or arg.startswith(_OUTPUT_PREFIXES):
            continue
        elif re.fullmatch(r"--?save-(?:stats|temps)(?:=.*)?", arg):
            continue
        elif arg.startswith("-Wp,"):
            flags.extend(_preprocessor_flags(arg))
        elif arg.startswith("-Wa,"):
            _assembler_flags(arg)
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
            raise _unsupported(arg)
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
        original_arguments = command_arguments(entry)
        if mappings:
            entry = map_paths(entry, mappings)
        cwd = Path(entry["directory"])
        source = (cwd / entry["file"]).resolve()
        if selected and source != Path(selected).resolve():
            continue
        arguments = command_arguments(entry)
        overrides = {}
        for original, mapped in zip(original_arguments, arguments, strict=True):
            decision = _override(original)
            if mapped in overrides and overrides[mapped] != decision:
                raise ValueError("path mapping makes replay overrides ambiguous")
            overrides[mapped] = decision
        kept = tuple(option for option, decision in overrides.items() if decision == "keep")
        compiler, *args = arguments
        if target and not _matches_target(target, entry, args):
            continue
        lang = language(source, args, cwd)
        if lang and "++" in lang:
            raise ValueError(f"C++ source not checked: {source}. Select a C build target")
        if lang not in ("c", "cpp-output"):
            continue
        if not cwd.is_absolute() or source in result:
            raise ValueError(f"{source} requires an absolute directory and one command")
        flags, input_name = _flags(args, source, cwd, entry.get("output"), overrides)
        if Path(compiler).name.lower() in ("ccac", "ccac.exe"):
            flags = ccac_flags(flags, kept)
        result[source] = Command(
            compiler, source, flags, cwd, input_name, kept, original_arguments[0]
        )
    if not result:
        raise ValueError(f"no C command for {selected or target or path}")
    return list(result.values())
