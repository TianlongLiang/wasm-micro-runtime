/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* C17: common shapes around a direct registration call. Each selector
 * registers the same two tables as register_direct.c. */
#include "demo_native.h"

#if defined(DEMO_GUARD_COUNT)
/* The count is tested for truth before each registration. */
bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    count = get_port_natives(&natives);
    if (count && !wasm_runtime_register_natives("port", natives, count))
        return false;
    count = get_status_natives(&natives);
    if (count && !wasm_runtime_register_natives("status", natives, count))
        return false;
    return true;
}
#elif defined(DEMO_GUARD_TERNARY)
/* The result is converted to an error code. */
int demo_init_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        return -1;
    count = get_status_natives(&natives);
    return wasm_runtime_register_natives("status", natives, count) ? 0 : -1;
}
#elif defined(DEMO_GUARD_MACRO)
/* A statement macro wraps each registration. */
#define DEMO_REGISTER(name, getter)                                  \
    do {                                                             \
        NativeSymbol *natives_;                                      \
        uint32_t count_ = getter(&natives_);                         \
        if (!wasm_runtime_register_natives(name, natives_, count_))  \
            return false;                                            \
    } while (0)

bool demo_register_natives(void)
{
    DEMO_REGISTER("port", get_port_natives);
    DEMO_REGISTER("status", get_status_natives);
    return true;
}
#else
/* A helper reports the failure. */
static bool register_module(const char *name, NativeSymbol *natives,
                            uint32_t count)
{
    if (!wasm_runtime_register_natives(name, natives, count)) {
        demo_log("cannot register %s", name);
        return false;
    }
    return true;
}

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count = get_port_natives(&natives);

    if (!register_module("port", natives, count))
        return false;
    count = get_status_natives(&natives);
    return register_module("status", natives, count);
}
#endif
