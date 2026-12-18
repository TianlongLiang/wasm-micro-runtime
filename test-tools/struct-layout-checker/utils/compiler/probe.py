"""Read constant C expressions from objects produced by the actual compiler."""
import json
from pathlib import Path
import re
import secrets
import struct
import subprocess
import tempfile

from .commands import has_line_markers, language


def measure(compiler, source, flags, cwd, expressions):
    """Read the target byte order and unsigned measurements from one object.

    The caller supplies build flags with output and dependency options removed.
    No linker, target process or object-format reader is involved.
    """
    if not expressions:
        return None, []
    # Random start/end words identify this batch even in objects containing
    # unrelated literals or debug information. Their order also gives us
    # the compiler's scalar byte order without relying on predefined macros.
    markers = [secrets.randbits(64) for _ in range(4)]
    name = "wamr_probe_" + secrets.token_hex(12)
    values = [f"{n}ULL" for n in markers[:2]]
    checks = []
    for i, expression in enumerate(expressions):
        value = f"(({expression}) | 0)"
        # Strict builds warn about unsigned >= 0 or <= ULLONG_MAX. Splitting
        # zero from positive and checking the high bits avoids both tautologies.
        checks.append(f"typedef char {name}_{i}[(({value} == 0 || {value} > 0) && "
                      f"(({value} >> 1) <= 9223372036854775807ULL)) ? 1 : -1];")
        values.append(value)
    values.extend(f"{n}ULL" for n in markers[2:])
    text = (f"typedef char {name}_width[sizeof(unsigned long long) == 8 ? 1 : -1];\n" +
            "\n".join(checks) + f"\nconst unsigned long long {name}[] = {{" +
            ",\n".join(values) + "};\n")
    data = _compile(compiler, source, flags, cwd, text, name)
    length = 8 * len(expressions)
    candidates = []
    for order, prefix in (("little", "<"), ("big", ">")):
        start = struct.pack(prefix + "QQ", *markers[:2])
        end = struct.pack(prefix + "QQ", *markers[2:])
        if data.count(start) == data.count(end) == 1:
            offset = data.index(start) + len(start)
            if data.index(end) == offset + length:
                candidates.append((order, list(struct.unpack_from(
                    prefix + str(len(expressions)) + "Q", data, offset))))
    if len(candidates) != 1:
        raise ValueError("compiler probe measurement payload is missing or ambiguous")
    return candidates[0]


def _compile(compiler, source, flags, cwd, text, name):
    source = (Path(cwd) / source).resolve()
    flags = list(flags)
    preprocessed = language(source, flags) == "cpp-output"
    if any(f == "-flto" or f.startswith("-flto=") for f in flags):
        # LTO emits compiler IR. Only the disposable measurement needs object data.
        flags.append("-fno-lto")
    prelude = ('#line 1 "<wamr-layout-probe>"\n'
            "#include <stddef.h>\n#include <limits.h>\n"
            "#if CHAR_BIT != 8 || ULLONG_MAX != 18446744073709551615ULL\n"
            '#error "probe requires octets and 64-bit unsigned long long"\n'
            "#endif\n")
    contents = source.read_bytes()
    if preprocessed or has_line_markers(contents):
        # Generated files can retain the line markers and expanded headers
        # from -E even when the build explicitly compiles them with -x c.
        prelude = f"typedef char {name}_octet[(unsigned char)-1 == 255 ? 1 : -1];\n"
        text = text.replace("offsetof(", "__builtin_offsetof(").replace("CHAR_MIN", "((char)-1)")
    with tempfile.TemporaryDirectory(prefix="wamr-probe-") as directory:
        # The original is the primary translation unit, so __INCLUDE_LEVEL__
        # and __FILE__ retain their original meanings. Random names prevent a
        # temporary file from shadowing an application header such as probe.c.
        probe = Path(directory) / (name + (".i" if preprocessed else ".c"))
        obj = Path(directory) / (name + ".o")
        try:
            prefix = b""
            if not preprocessed:
                prefix = f"#line 1 {json.dumps(str(source), ensure_ascii=False)}\n".encode()
                first_quote = next((i for i, f in enumerate(flags) if f.startswith("-iquote")),
                                   len(flags))
                flags[first_quote:first_quote] = ["-iquote", str(source.parent)]
            probe.write_bytes(prefix + contents + b"\n" + (prelude + text).encode())
            result = subprocess.run([str(compiler), *flags, "-c", str(probe), "-o", str(obj)],
                                    cwd=cwd, capture_output=True, text=True, timeout=120)
            if result.returncode or re.search(r"\berror:", result.stderr):
                raise ValueError(f"compiler probe failed: {result.stderr.strip()}")
            data = obj.read_bytes()
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"compiler probe failed: {exc}") from exc
    return data


def measure_objects(compiler, source, flags, cwd, objects):
    """Read initialized record bytes framed by unique octet arrays."""
    if not objects:
        return []
    def frame(data):
        return ",".join(str(v) for v in data)

    declarations, frames = [], []
    for typ, initializer in objects:
        name = "wamr_object_" + secrets.token_hex(12)
        start, end = secrets.token_bytes(64), secrets.token_bytes(64)
        declarations.append(f"const struct {{ unsigned char start[64]; {typ} value; "
                            f"unsigned char end[64]; }} {name} = "
                            f"{{ {{{frame(start)}}}, {{{initializer}}}, {{{frame(end)}}} }};")
        frames.append((start, end))
    # Negative all-bit patterns intentionally convert into unsigned bitfields.
    # Scope diagnostics to generated declarations. Application warnings retain
    # the exact build policy and the object reader still validates every bit.
    diagnostics = """#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wsign-conversion"
#pragma GCC diagnostic ignored "-Woverflow"
#pragma GCC diagnostic ignored "-Wconversion"
"""
    generated = diagnostics + "\n".join(declarations) + "\n#pragma GCC diagnostic pop\n"
    data = _compile(compiler, source, flags, cwd, generated,
                    "wamr_objects_" + secrets.token_hex(12))
    result = []
    for start, end in frames:
        if data.count(start) != 1 or data.count(end) != 1:
            raise ValueError("compiler object payload is missing or ambiguous")
        first, last = data.index(start) + len(start), data.index(end)
        if last < first:
            raise ValueError("compiler object payload framing is reversed")
        result.append(data[first:last])
    return result
