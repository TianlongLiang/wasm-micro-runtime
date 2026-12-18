/* C1: table-driven registration with a logging macro in the failure branch.
 * Build with -DDEMO_LOG_PLAIN_CALL for the control case, where the failure
 * branch calls the logging function directly. */
#include "demo_native.h"

void demo_log_write(const char *func, const char *fmt, ...);

extern int demo_log_level;

#ifdef DEMO_LOG_PLAIN_CALL
#define DEMO_LOG_ERR(...) demo_log_write(__VA_ARGS__)
#else
/* The usual shape of a logging macro: a statement block that checks the level
 * and adds the calling function. */
#define DEMO_LOG_ERR(...)                              \
    do {                                               \
        if (demo_log_level >= 1)                       \
            demo_log_write(__func__, __VA_ARGS__);     \
    } while (0)
#endif

enum { MOD_PORT, MOD_STATUS, MOD_NUM };

static const struct {
    const char *name;
    uint32_t (*get_natives)(NativeSymbol **natives);
} modules[MOD_NUM] = {
    [MOD_PORT] = { "port", get_port_natives },
    [MOD_STATUS] = { "status", get_status_natives },
};

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    for (uint32_t i = 0; i < MOD_NUM; i++) {
        const char *name = modules[i].name;

        count = modules[i].get_natives(&natives);
        if (count && !wasm_runtime_register_natives(name, natives, count)) {
            DEMO_LOG_ERR("cannot register %s", name);
            goto fail;
        }
    }
    return true;
fail:
    wasm_runtime_destroy();
    return false;
}
