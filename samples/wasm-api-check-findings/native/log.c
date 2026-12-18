/* Native "log" module with a variadic import. */
#include "demo_native.h"

int log_write(wasm_exec_env_t exec_env, int level, const char *fmt, void *va)
{
    return level;
}

int log_write_dict(wasm_exec_env_t exec_env, int32_t level, int32_t id)
{
    return level;
}

static NativeSymbol log_natives[] = {
#ifdef DEMO_LOG_DICT
    { "demo_log_dict", log_write_dict, "(ii)i", NULL },
#else
    { "demo_log", log_write, "(i$*)i", NULL },
#endif
};

uint32_t get_log_natives(NativeSymbol **natives)
{
    *natives = log_natives;
    return sizeof(log_natives) / sizeof(log_natives[0]);
}
