/* Register each module through a table of getters. */
#include "demo_native.h"

static const struct {
    const char *name;
    uint32_t (*get_natives)(NativeSymbol **natives);
} modules[] = {
    { "vision", get_vision_natives },
    { "sensor", get_sensor_natives },
    { "log", get_log_natives },
};

bool demo_register_natives(void)
{
    for (uint32_t i = 0; i < sizeof(modules) / sizeof(modules[0]); i++) {
        const char *name = modules[i].name;
        NativeSymbol *natives;
        uint32_t count = modules[i].get_natives(&natives);

        if (!wasm_runtime_register_natives(name, natives, count))
            return false;
    }
    return true;
}
