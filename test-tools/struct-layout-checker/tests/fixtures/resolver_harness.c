#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <stdlib.h>
typedef uint8_t uint8;
typedef uint32_t uint32;
typedef struct {
    uint32 param_count, result_count;
    uint8 types[128];
} WASMFuncType;
typedef struct {
    const char *symbol;
    void *func_ptr;
    const char *signature;
    void *attachment;
} NativeSymbol;
typedef struct NativeSymbolsNode {
    struct NativeSymbolsNode *next;
    const char *module_name;
    NativeSymbol *native_symbols;
    uint32 n_native_symbols;
    bool call_conv_raw;
} NativeSymbolsNode;
static NativeSymbolsNode *g_native_symbols_list;
#define WASM_ENABLE_WAMR_COMPILER 0
#define LOG_WARNING(...) ((void)0)
#define VALUE_TYPE_F64 0x7c
#define VALUE_TYPE_F32 0x7d
#define VALUE_TYPE_I64 0x7e
#define VALUE_TYPE_I32 0x7f
#define VALUE_TYPE_EXTERNREF 0x6f
#define WASM_ENABLE_GC 0

/* WAMR_RESOLVER_SOURCE */
int
main(int argc, char **argv)
{
    if (argc != 4)
        return 2;
    WASMFuncType type = { 0 };
    type.param_count = strlen(argv[2]);
    type.result_count = strlen(argv[3]);
    const char *codes = "FfIir";
    const uint8 values[] = { 0x7c, 0x7d, 0x7e, 0x7f, 0x6f };
    unsigned count = 0;
    for (int argument = 2; argument < 4; argument++) {
        for (int i = 0; argv[argument][i]; i++) {
            const char *code = strchr(codes, argv[argument][i]);
            if (!code || count == sizeof(type.types))
                return 2;
            type.types[count++] = values[code - codes];
        }
    }
    NativeSymbol symbol = { "foo", (void *)1,
                            !strcmp(argv[1], "<NULL>") ? NULL : argv[1], NULL };
    NativeSymbolsNode node = { NULL, "env", &symbol, 1, false };
    g_native_symbols_list = &node;
    const char *signature = NULL;
    void *attachment = NULL;
    bool raw = false;
    return wasm_native_resolve_symbol("env", "_foo", &type, &signature,
                                      &attachment, &raw)
               ? 0
               : 1;
}
