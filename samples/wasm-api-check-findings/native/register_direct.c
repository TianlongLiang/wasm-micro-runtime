/* One registration call per module. The checker resolves these. */
#include "demo_native.h"

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    count = get_vision_natives(&natives);
    if (!wasm_runtime_register_natives("vision", natives, count))
        return false;
    count = get_sensor_natives(&natives);
    if (!wasm_runtime_register_natives("sensor", natives, count))
        return false;
    count = get_log_natives(&natives);
    if (!wasm_runtime_register_natives("log", natives, count))
        return false;
    return true;
}
