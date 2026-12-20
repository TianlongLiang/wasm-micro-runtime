"""Use the recorded build compiler before Clang declaration discovery."""

import re
import tempfile
from pathlib import Path

from .commands import language
from .llvm import extract
from .process import run

_FEATURE = re.compile(r"(?:WASM_ENABLE|WAMR_BUILD)_(?:REF_TYPES|GC|STRINGREF|MEMORY64)$")


def _features(defines):
    macros = {}
    for line in defines.splitlines():
        match = re.fullmatch(r"#define (\w+)(.*)", line)
        if match:
            name, body = match.groups()
            macros[name] = None if body.startswith("(") else body.strip()

    def boolean(name, depth=0):
        text = macros.get(name)
        if text is None or depth > 20:
            return None
        tokens = re.findall(r"\w+|[^\s]", text)
        tokens = [t for t in tokens if t not in ("(", ")")]
        if len(tokens) != 1:
            return None
        value = tokens[0]
        if value in macros:
            return boolean(value, depth + 1)
        value = value.rstrip("uUlL")
        try:
            base = 16 if value.lower().startswith("0x") else 8 if value.startswith("0") else 10
            return int(int(value, base) != 0)
        except ValueError:
            return None

    return {name: boolean(name) for name in macros if _FEATURE.fullmatch(name)}


def preprocess(compiler, source, flags, cwd):
    generated = language(source, flags) == "cpp-output"
    defines = run(
        [
            compiler,
            *flags,
            "-dM",
            "-E",
            *(["-x", "c", "/dev/null"] if generated else [str(source)]),
        ],
        cwd,
    )
    if re.search(r"^#define __cplusplus\b", defines, re.M):
        raise ValueError("the API checker accepts C sources only")
    preprocessed = (
        (Path(cwd) / source).read_text()
        if generated
        else run([compiler, *flags, "-E", str(source)], cwd)
    )
    return defines, preprocessed


def parse(source, text, defines, flags, cwd, *, mode="native", implementation=False):
    with tempfile.TemporaryDirectory(prefix=f"wamr-{mode}-") as temporary:
        path = Path(temporary) / f"{mode}.i"
        path.write_text(text)
        unit = extract(mode, path, [*flags, "-x", "cpp-output"], cwd, implementation=implementation)
    unit["source"] = str((Path(cwd) / source).resolve())
    unit["feature_macros"] = _features(defines)
    return unit
