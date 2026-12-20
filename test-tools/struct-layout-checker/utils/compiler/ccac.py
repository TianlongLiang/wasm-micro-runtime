"""Use MetaWare for ARC preprocessing and measurement, Clang for C discovery."""

import re
from copy import deepcopy

from .commands import ccac_flags
from .gcc import prepare_for_clang
from .preprocessed import parse, preprocess
from .probe import ConstantBatch, measure

# The definitions for these ARC intrinsics are implicit in MetaWare. A
# preprocessed file cannot use -include, so prepend declarations for parsing.
_INTRINSICS = """unsigned int _lr(unsigned int);
void _sr(unsigned int, unsigned int);
void _nop(void);
"""


def discover(command, *, implementation=False):
    # Both -dM and -E must produce compiler input without the driver banner.
    # Also cover drivers identified by their version rather than their name.
    command.flags = ccac_flags(command.flags, getattr(command, "replay_keep", ()))
    flags = command.flags
    if "-Hnocopyr" not in flags:
        flags = ["-Hnocopyr", *flags]
    defines, text = preprocess(command.compiler, command.input_name, flags, command.cwd)
    if not defines.strip():
        raise ValueError(
            f"{command.compiler} produced no output for the replayed macro query. "
            "Review front-end and output options and use --replay-drop=OPTION"
        )
    macros = dict(re.findall(r"^#define (\w+)(?:[ \t]+(.*))?$", defines, re.M))
    little = macros.get("__BYTE_ORDER__") in ("__ORDER_LITTLE_ENDIAN__", "1234") or (
        "__BYTE_ORDER__" not in macros
        and "__LITTLE_ENDIAN__" in macros
        and "__BIG_ENDIAN__" not in macros
    )
    if (
        "__CCAC__" not in macros
        or not little
        or macros.get("__SIZEOF_POINTER__") != "4"
        or any(macros.get(m, "4") != "4" for m in ("__SIZEOF_INT__", "__SIZEOF_LONG__"))
    ):
        raise ValueError("ccac discovery requires a little-endian ILP32 ARC configuration")
    # Use a compatible parser for the preprocessed C only. Never assemble ARC
    # code or determine the native calling convention using this target.
    # Host ILP32 drivers can emit x86-specific types (including __float128)
    # in standard headers. Match their reported ABI for parsing only.
    target = "i386-linux-gnu" if "__i386__" in macros else "arm-none-eabi"
    if "__i386__" in macros and "__GNUC__" in macros and "__clang__" not in macros:
        text = prepare_for_clang(defines, text)
    flags = ["--target=" + target, "-fshort-enums"]
    flags.extend(
        f
        for f in command.flags
        if f.startswith(
            (
                "-std=",
                "-fpack-struct",
                "-fshort-",
                "-fno-short-",
                "-fsigned-char",
                "-funsigned-char",
            )
        )
    )
    unit = parse(
        command.source,
        _INTRINSICS + text,
        defines,
        flags,
        command.cwd,
        implementation=implementation,
    )
    unit["target"] = "arc-ccac"
    for fact in unit["registration_calls"] + unit["getters"]:
        if fact.get("count_needs_layout"):
            fact["unresolved"] = True
    return unit


def measure_wrappers(rows):
    """Batch ABI queries by wrapper definition, including scalar pointees."""
    groups = {}
    for row in rows:
        unit, fn = row["unit"], row["function"]
        if unit and unit["target"] == "arc-ccac" and fn and fn["defined"]:
            _, functions = groups.setdefault(unit["source"], (unit, {}))
            # Different registrations can hold distinct facts for the same wrapper.
            functions[id(fn)] = fn
    for unit, functions in groups.values():
        _measure_batch(unit, list(functions.values()))


def _measure_batch(unit, functions):
    copies = deepcopy(functions)
    try:
        _measure_types(unit, copies)
    except ValueError as exc:
        if len(functions) == 1:
            functions[0]["probe_error"] = str(exc)
            return
        middle = len(functions) // 2
        _measure_batch(unit, functions[:middle])
        _measure_batch(unit, functions[middle:])
        return
    for original, measured in zip(functions, copies):
        original.clear()
        original.update(measured)


def _measure_types(unit, functions):
    command = unit["_command"]
    batch = ConstantBatch()

    def collect(typ):
        kind = typ.get("kind")
        if kind == "pointer":
            batch.read(typ, "size", "sizeof(void *)")
            collect(typ.get("pointee", {}))
        elif kind in ("int", "float", "bool", "enum"):
            name = typ["spelling"]
            if kind == "enum" and re.search(r"\((?:unnamed|anonymous)\b", name):
                raise ValueError("cannot measure anonymous enum type without a C type name")
            if typ.get("block_scope"):
                raise ValueError(f"type {name} is outside the scope of the file-level probe")
            batch.read(typ, "size", f"sizeof({name})")
            batch.read(typ, "align", f"_Alignof({name})")
            if kind in ("int", "enum"):
                batch.read(typ, "signed", f"(({name})-1 < ({name})0)")
            if kind == "enum":
                batch.enum_values(typ)

    for fn in functions:
        for typ in [*fn["params"], fn["result"]]:
            collect(typ)
        for evidence in fn.get("memory_evidence", []):
            if evidence.get("kind") in ("offset", "record_cast"):
                collect(evidence["native_type"])
    order, sizes = measure(
        command.compiler,
        command.input_name,
        command.flags,
        command.cwd,
        ["sizeof(void *)", "sizeof(int)", "sizeof(long)", *batch.expressions],
        undefines=batch.identifiers,
    )
    if order != "little" or sizes[:3] != [4, 4, 4]:
        raise ValueError(f"{command.source}: compiler measurements disagree with ILP32 ARC")
    unit["endian"] = order
    batch.assign(sizes[3:])
