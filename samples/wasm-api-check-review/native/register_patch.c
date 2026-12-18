/* V1: the table returned by a getter is changed before registration. */
#include "demo_native.h"

/* A second implementation of demo_app_port_get_name with another record. */
typedef struct {
    char label[16];
    uint32_t id;
} port_name_v2_t;

static int port_get_name_v2(wasm_exec_env_t exec_env, port_name_v2_t *out)
{
    out->id = 8;
    return 0;
}

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count = get_port_natives(&natives);

    /* Select an implementation at startup. Entry 1 is demo_app_port_get_name. */
    natives[1].func_ptr = (void *)port_get_name_v2;
    if (!wasm_runtime_register_natives("port", natives, count))
        return false;
    count = get_status_natives(&natives);
    return wasm_runtime_register_natives("status", natives, count);
}
