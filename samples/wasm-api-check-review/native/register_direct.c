/* One registration call per module. The checker resolves these. */
#include "demo_native.h"

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        return false;
    count = get_status_natives(&natives);
    if (!wasm_runtime_register_natives("status", natives, count))
        return false;
    return true;
}
