"""Replay Clang commands for C declaration and registration discovery."""

from .commands import language
from .llvm import extract
from .preprocessed import parse, preprocess
from .process import run


def discover(compiler, source, flags, cwd, mode, *, implementation=False):
    target = run([compiler, *flags, "-print-effective-triple"], cwd).strip()
    if mode == "guest" and not target.startswith("wasm32"):
        raise ValueError(f"{source} must target wasm32, got {target}")
    if mode == "native" and target.startswith("wasm"):
        raise ValueError(f"{source} must target the native host")

    # These code generation options can be unsupported by the analyzer.
    replay = [f for f in flags if f not in ("-mindirect-branch-register", "-fno-plt")]
    if not any(f in ("-target", "--target") or f.startswith("--target=") for f in replay):
        replay.insert(0, "--target=" + target)
    if language(source, flags) == "cpp-output":
        unit = extract(mode, cwd / source, replay, cwd, implementation=implementation)
    else:
        # Even different patch builds of Clang can select different declarations.
        # Use the recorded driver for header lookup, builtin macros and conditionals.
        # Each half of the split command legitimately ignores some driver options.
        defines, text = preprocess(compiler, source, [*flags, "-Qunused-arguments"], cwd)
        unit = parse(
            source,
            text,
            defines,
            [*replay, "-Qunused-arguments"],
            cwd,
            mode=mode,
            implementation=implementation,
        )
    if unit["target"] != target:
        raise ValueError(f"{source} compiler target {target} differs from replay {unit['target']}")
    return unit
