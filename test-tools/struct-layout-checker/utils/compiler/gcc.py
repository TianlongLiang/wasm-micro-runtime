"""Discover C declarations from the source GCC actually preprocesses."""

import re

from .preprocessed import parse, preprocess
from .process import run


def _for_clang(source):
    # Clang 18 lacks GCC's deallocator annotation. Its argument describes
    # static analyzer ownership, with no effect on the declared C ABI.
    # GCC's stdatomic.h also spells C11 operations using GNU builtins that
    # Clang rejects for _Atomic pointers. Translate only the header's macro
    # expansions. Keep ordinary calls, string literals and the ABI unchanged.
    pattern = re.compile(
        r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|'
        r"/\*.*?\*/|//[^\n]*|"
        r"(?P<store>\b__atomic_store\s*\(\s*__atomic_store_ptr\s*,\s*&__atomic_store_tmp\b)|"
        r'(?P<fetch>\b__atomic_fetch_(?:add|sub))(?=\s*\(\(\s*\n# \d+ ")|'
        r"(?P<attribute>__attribute__\s*\(\(\s*__malloc__\s*"
        r"(?P<arguments>\(\s*[A-Za-z_]\w*\s*,\s*\d+\s*\))\s*\)\))",
        re.S,
    )

    def normalize(match):
        if match.group("store"):
            return (
                match.group()
                .replace("__atomic_store", "__c11_atomic_store", 1)
                .replace("&__atomic_store_tmp", "__atomic_store_tmp")
            )
        if match.group("fetch"):
            return match.group().replace("__atomic_", "__c11_atomic_")
        if not match.group("attribute"):
            return match.group()
        text = match.group()
        start = match.start("arguments") - match.start()
        stop = match.end("arguments") - match.start()
        return text[:start] + re.sub(r"[^\n]", " ", text[start:stop]) + text[stop:]

    return pattern.sub(normalize, source)


def prepare_for_clang(defines, preprocessed):
    # GCC's glibc declarations use the C floating type spelling that Clang
    # exposes as __float128 on x86. Preserve the original preprocessor branches.
    macro_values = dict(re.findall(r"^#define (\w+) (.*)$", defines, re.M))
    aliases = []
    for name, base, spelling in [
        ("FLT32", "FLT", "float"),
        ("FLT64", "DBL", "double"),
        ("FLT32X", "DBL", "double"),
        ("FLT64X", "LDBL", "long double"),
    ]:
        if all(
            macro_values.get("__" + name + "_" + part + "__") is not None
            and macro_values["__" + name + "_" + part + "__"]
            == macro_values.get("__" + base + "_" + part + "__")
            for part in ("MANT_DIG", "MAX_EXP")
        ):
            aliases.append("typedef " + spelling + " _Float" + name[3:].lower() + ";")
    if macro_values.get("__SIZEOF_FLOAT128__") == "16":
        aliases.append("typedef __float128 _Float128;")
    preprocessed = "\n".join(aliases) + "\n" + preprocessed
    return _for_clang(preprocessed)


def discover(compiler, source, flags, cwd, *, implementation=False):
    """Use GCC for preprocessing and Clang only to discover semantic candidates.

    Layout facts returned here remain candidates for the actual compiler's
    independent probes. Unsupported GCC syntax or target flags must fail.
    """
    flags = list(flags)
    target = run([compiler, *flags, "-dumpmachine"], cwd).strip()
    if not re.fullmatch(r"[a-zA-Z0-9_.+-]+", target):
        raise ValueError("GCC did not report a usable target triple")
    defines, preprocessed = preprocess(compiler, source, flags, cwd)
    preprocessed = prepare_for_clang(defines, preprocessed)
    # Preprocessing already applied include paths, definitions and language
    # conditions. Clang still needs flags governing ABI and language semantics.
    abi_flags = (
        "-m",
        "-std=",
        "-fshort-",
        "-fno-short-",
        "-fpack-struct",
        "-fsigned-char",
        "-funsigned-char",
        "-fno-signed-char",
        "-fno-unsigned-char",
        "-fms-extensions",
        "-fno-ms-extensions",
    )
    replay = [f for f in flags if f.startswith(abi_flags) and f != "-mindirect-branch-register"]
    return parse(
        source,
        preprocessed,
        defines,
        ["--target=" + target, *replay],
        cwd,
        implementation=implementation,
    )
