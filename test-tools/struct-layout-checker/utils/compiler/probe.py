"""Read constant C expressions from objects produced by the actual compiler."""

import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from .commands import language
from .process import run


class ConstantBatch:
    """Record each C expression once and fill all facts that need its value."""

    def __init__(self):
        self._destinations = {}
        self._enums = []
        self.identifiers = set()

    def read(self, dest, key, expr):
        self._destinations.setdefault(expr, []).append((dest, key))

    @property
    def expressions(self):
        return list(self._destinations)

    def enum_values(self, typ, *, wide=False):
        for name in typ["values"]:
            self.identifiers.add(name)
            parts = {}
            self.read(parts, "negative", f"({name}) < 0")
            self.read(parts, "low", f"(unsigned long long)({name})")
            if wide:
                self.read(parts, "high", f"((unsigned __int128)({name})) >> 64")
            self._enums.append((typ, name, parts))

    def assign(self, values):
        for destinations, value in zip(self._destinations.values(), values, strict=True):
            for dest, key in destinations:
                dest[key] = bool(value) if key == "signed" else value
        for typ, name, parts in self._enums:
            width = 128 if "high" in parts else 64
            if typ.get("size", 0) * 8 > width:
                raise ValueError(f"unsupported scalar enum width for {name}")
            value = parts["low"] | (parts.get("high", 0) << 64)
            if parts["negative"]:
                value -= 1 << width
            typ["values"][name] = value if -(1 << 63) <= value < (1 << 63) else str(value)


def measure(compiler, source, flags, cwd, expressions, *, undefines=()):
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
        checks.append(
            f"typedef char {name}_{i}[(({value} == 0 || {value} > 0) && "
            f"(({value} >> 1) <= 9223372036854775807ULL)) ? 1 : -1];"
        )
        values.append(value)
    values.extend(f"{n}ULL" for n in markers[2:])
    text = (
        f"typedef char {name}_width[sizeof(unsigned long long) == 8 ? 1 : -1];\n"
        + "\n".join(checks)
        + f"\nextern const unsigned long long {name}[];\n"
        + f"const unsigned long long {name}[] = {{"
        + ",\n".join(values)
        + "};\n"
    )
    data = _compile(compiler, source, flags, cwd, text, name, undefines=undefines)
    length = 8 * len(expressions)
    candidates = []
    for order, prefix in (("little", "<"), ("big", ">")):
        start = struct.pack(prefix + "QQ", *markers[:2])
        end = struct.pack(prefix + "QQ", *markers[2:])
        if data.count(start) == data.count(end) == 1:
            offset = data.index(start) + len(start)
            if data.index(end) == offset + length:
                candidates.append(
                    (
                        order,
                        list(
                            struct.unpack_from(prefix + str(len(expressions)) + "Q", data, offset)
                        ),
                    )
                )
    if len(candidates) != 1:
        raise ValueError("compiler probe measurement payload is missing or ambiguous")
    return candidates[0]


def _compile(compiler, source, flags, cwd, text, name, *, undefines=()):
    input_name = str(source)
    source = Path(cwd) / input_name
    driver = Path(shutil.which(compiler) or compiler).resolve().name
    # Measurements need initialized data in a normal object, even when the
    # release build requests compiler IR or internalizes external declarations.
    flags = [
        f
        for f in flags
        if f != "-emit-llvm" and not (driver.lower() in ("ccac", "ccac.exe") and f == "-BC")
    ]
    if "-fwhole-program" in flags:
        flags.append("-fno-whole-program")
    preprocessed = language(source, flags) == "cpp-output"
    if any(f == "-flto" or f.startswith("-flto=") for f in flags):
        # LTO emits compiler IR. Only the disposable measurement needs object data.
        flags.append("-fno-lto")
    # Generated text compiled with -x c may already contain expanded headers.
    # Re-including them can redefine types even without any line markers.
    contents = source.read_bytes()
    prelude = f"typedef char {name}_octet[(unsigned char)-1 == 255 ? 1 : -1];\n"
    if not preprocessed:
        # Later macros must not replace identifiers from earlier declarations.
        prelude = "".join(f"#undef {symbol}\n" for symbol in sorted(undefines)) + prelude
    text = re.sub(r"\boffsetof\(", "__builtin_offsetof(", text)
    with tempfile.TemporaryDirectory(prefix="wamr-probe-") as directory:
        # The original is the primary translation unit, so __INCLUDE_LEVEL__
        # and __FILE__ retain their original meanings. Random names prevent a
        # temporary file from shadowing an application header such as probe.c.
        probe = Path(directory) / (name + (".i" if preprocessed else ".c"))
        obj = Path(directory) / (name + ".o")
        try:
            prefix = b""
            if not preprocessed:
                prefix = f"#line 1 {json.dumps(input_name, ensure_ascii=False)}\n".encode()
                # GCC expands __BASE_FILE__ from the physical input even
                # after #line. Map just the disposable probe on GCC drivers.
                directory = os.path.dirname(input_name)
                if re.fullmatch(r"(?:.*-)?gcc(?:-[\d.]+)?", driver):
                    flags.append(f"-fmacro-prefix-map={probe}={input_name}")
                    if not directory:
                        # GCC normally spells a sibling header as "api.h".
                        # Map only the injected quote path, leaving the
                        # build's own relative include paths unchanged.
                        directory = os.path.join(cwd, ".")
                        flags.append(f"-fmacro-prefix-map={directory}/=")
                first_quote = next(
                    (i for i, f in enumerate(flags) if f.startswith("-iquote")),
                    len(flags),
                )
                flags[first_quote:first_quote] = ["-iquote", directory or "."]
            probe.write_bytes(prefix + contents + b"\n" + (prelude + text).encode())
            run(
                [str(compiler), *flags, "-c", str(probe), "-o", str(obj)],
                cwd,
                probe=True,
            )
            return obj.read_bytes()
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"compiler probe failed: {exc}") from exc


def measure_objects(compiler, source, flags, cwd, objects, *, undefines=()):
    """Read initialized record bytes framed by unique octet arrays."""
    if not objects:
        return []

    def frame(data):
        return ",".join(str(v) for v in data)

    declarations, frames = [], []
    for typ, initializer, alignment in objects:
        name = "wamr_object_" + secrets.token_hex(12)
        start, end = secrets.token_bytes(64), secrets.token_bytes(64)
        # Put any frame padding before the marker, outside the measured bytes.
        padding = -len(start) % alignment
        prefix = f"unsigned char pad[{padding}]; " if padding else ""
        declarations.append(
            f"struct {name}_frame {{ {prefix}unsigned char start[64]; {typ} value; "
            f"unsigned char end[64]; }};\n"
            f"extern const struct {name}_frame {name};\n"
            f"const struct {name}_frame {name} = "
            f"{{ .start = {{{frame(start)}}}, .value = {{{initializer}}}, "
            f".end = {{{frame(end)}}} }};"
        )
        frames.append((start, end))
    # Negative all-bit patterns intentionally convert into unsigned bitfields.
    # Scope diagnostics to generated declarations. Application warnings retain
    # the exact build policy and the object reader still validates every bit.
    diagnostics = """#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wpragmas"
#pragma GCC diagnostic ignored "-Wassign-enum"
#pragma GCC diagnostic ignored "-Wsign-conversion"
#pragma GCC diagnostic ignored "-Woverflow"
#pragma GCC diagnostic ignored "-Wconversion"
"""
    generated = diagnostics + "\n".join(declarations) + "\n#pragma GCC diagnostic pop\n"
    data = _compile(
        compiler,
        source,
        flags,
        cwd,
        generated,
        "wamr_objects_" + secrets.token_hex(12),
        undefines=undefines,
    )
    result = []
    for start, end in frames:
        if data.count(start) != 1 or data.count(end) != 1:
            raise ValueError("compiler object payload is missing or ambiguous")
        first, last = data.index(start) + len(start), data.index(end)
        if last < first:
            raise ValueError("compiler object payload framing is reversed")
        result.append(data[first:last])
    return result
