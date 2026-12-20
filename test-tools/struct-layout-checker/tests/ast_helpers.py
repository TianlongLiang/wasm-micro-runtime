"""Extract declaration facts from a C test fixture."""

from utils.compiler.llvm import extract as read_facts


def extract(tmp_path, text, mode="native", flags=()):
    source = tmp_path / "fixture.c"
    source.write_text(text)
    return read_facts(mode, source, ["-std=c11", *flags], implementation=True)


NATIVE_SYMBOL = """
typedef struct NativeSymbol {
    const char *symbol;
    void *func_ptr;
    const char *signature;
    void *attachment;
} NativeSymbol;
"""

REGISTRATION_DECL = (
    "extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);\n"
)
NATIVE_SYMBOLS = NATIVE_SYMBOL + REGISTRATION_DECL

PRELUDE = (
    NATIVE_SYMBOL
    + """
typedef void *wasm_exec_env_t;
typedef struct { unsigned value; float matrix[2][3]; } Payload;
static int wrapper(wasm_exec_env_t env, const Payload *p, unsigned n) { return 0; }
"""
)

REGISTRATION = (
    PRELUDE
    + """
static NativeSymbol table[] = {{"api", wrapper, "(*~)i", 0}};
"""
    + REGISTRATION_DECL
)
