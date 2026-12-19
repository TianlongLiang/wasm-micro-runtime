"""Map recorded paths to the local checkout and compiler."""

import re
import shlex
from pathlib import Path


def source_position(unit, location):
    """Resolve includes against the mapped command directory, keeping line and column."""
    parts = location.rsplit(":", 2)
    if len(parts) != 3 or not all(x.isdigit() for x in parts[1:]):
        return location
    command = unit.get("_command")
    base = command.cwd if command else Path.cwd()
    return (base / parts[0]).resolve(), parts[1], parts[2]


def parse_mappings(path_maps):
    """Resolve the longest directory or executable prefix first."""
    mappings = []
    for spec in path_maps:
        old, _, new = spec.partition("=")
        if not old or not Path(new).is_absolute():
            raise ValueError("--native-path-map requires FROM=/absolute/local/path")
        mappings.append((old.replace("\\", "/").rstrip("/"), new.rstrip("/")))
    mappings.sort(key=lambda pair: len(pair[0]), reverse=True)
    return mappings


def _windows_arguments(command):
    """Decode the backslash/quote convention used by Windows CMake commands."""
    result, word = [], []
    quoted = started = False
    i = 0
    while i < len(command):
        character = command[i]
        if character in " \t" and not quoted:
            if started:
                result.append("".join(word))
                word, started = [], False
            i += 1
            continue
        started = True
        if character == "\\":
            begin = i
            while i < len(command) and command[i] == "\\":
                i += 1
            count = i - begin
            if i < len(command) and command[i] == '"':
                word.extend("\\" * (count // 2))
                if count % 2:
                    word.append('"')
                else:
                    quoted = not quoted
                i += 1
            else:
                word.extend("\\" * count)
            continue
        if character == '"':
            quoted = not quoted
        else:
            word.append(character)
        i += 1
    if quoted:
        raise ValueError("unterminated quote in Windows compiler command")
    if started:
        result.append("".join(word))
    return result


def command_arguments(entry):
    """Decode recorded arguments before changing option or path spellings."""
    if entry.get("arguments"):
        return entry["arguments"]
    command = entry["command"]
    return (
        _windows_arguments(command)
        if re.match(r"^[A-Za-z]:[\\/]", entry["directory"])
        else shlex.split(command)
    )


def map_paths(entry, mappings):
    """Relocate paths while preserving compiler definitions and their escapes."""

    def translate(value):
        path = value.replace("\\", "/")
        for old, new in mappings:
            windows = re.match(r"^[A-Za-z]:(/|$)", old) is not None
            compare, prefix = (path.casefold(), old.casefold()) if windows else (path, old)
            if compare == prefix:
                return new or "/"
            if compare.startswith(prefix + "/"):
                # A folded character can occupy several code points. Split
                # the original spelling at the matched directory boundary.
                return new + "/" + path.split("/", old.count("/") + 1)[-1]
        return path

    path_options = (
        "-idirafter",
        "-isysroot",
        "-isystem",
        "-iquote",
        "-include",
        "-imacros",
        "--sysroot=",
        "-I",
        "-B",
        "-o",
    )

    def forwarded(arg):
        # Forwarded -D/-U operands are definitions, even when they contain
        # drive separators or backslashes. Only actual paths are relocated.
        parts = arg[4:].split(",")
        mapped, definition, path_operand = [], False, False
        for part in parts:
            if definition:
                mapped.append(part)
                definition = False
            elif path_operand:
                mapped.append(translate(part))
                path_operand = False
            elif part in ("-D", "-U"):
                mapped.append(part)
                definition = True
            elif part.startswith(("-D", "-U")):
                mapped.append(part)
            elif part in (
                "-I",
                "-isystem",
                "-iquote",
                "-idirafter",
                "-include",
                "-imacros",
                "-MD",
                "-MMD",
                "-MF",
            ):
                mapped.append(part)
                path_operand = True
            elif part.startswith("-I") and len(part) > 2:
                mapped.append("-I" + translate(part[2:]))
            else:
                mapped.append(part)
        return arg[:4] + ",".join(mapped)

    def argument(arg):
        if arg.startswith("-Wp,"):
            return forwarded(arg)
        if not arg.startswith("-"):
            return translate(arg)
        for prefix in path_options:
            if arg.startswith(prefix) and len(arg) > len(prefix):
                return prefix + translate(arg[len(prefix) :])
        if "=" in arg and not arg.startswith(("-D", "-U")):
            key, value = arg.split("=", 1)
            return key + "=" + translate(value)
        return arg

    args = command_arguments(entry)
    mapped, definition = [], False
    for arg in args:
        mapped.append(arg if definition else argument(arg))
        definition = not definition and arg in ("-D", "-U")
    result = dict(entry, arguments=mapped)
    for key in ("directory", "file", "output"):
        if entry.get(key):
            result[key] = translate(entry[key])
    return result
