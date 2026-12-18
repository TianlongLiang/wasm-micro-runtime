/* V3: registration through a library function outside the compilation database. */
#include "demo_native.h"

/* Provided by a prebuilt library. Its source is not in the database. */
bool sdk_register_module(const char *name, NativeSymbol *natives, uint32_t count);

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count = get_port_natives(&natives);

    if (!sdk_register_module("port", natives, count))
        return false;
    count = get_status_natives(&natives);
    return sdk_register_module("status", natives, count);
}
