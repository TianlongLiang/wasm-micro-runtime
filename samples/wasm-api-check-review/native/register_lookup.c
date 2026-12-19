/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* C12: the tables are also read by a lookup that never changes them. */
#include <string.h>

#include "demo_native.h"

static bool demo_native_listed(const char *name, const NativeSymbol *list,
                               uint32_t count)
{
    for (uint32_t i = 0; i < count; i++) {
        if (strcmp(list[i].symbol, name) == 0)
            return true;
    }
    return false;
}

/* Reports whether one of the modules provides a function of this name. */
bool demo_has_native(const char *name)
{
    NativeSymbol *natives;
    uint32_t count;

    count = get_status_natives(&natives);
    if (demo_native_listed(name, natives, count))
        return true;
    count = get_port_natives(&natives);
    return demo_native_listed(name, natives, count);
}

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        return false;
    count = get_status_natives(&natives);
    return wasm_runtime_register_natives("status", natives, count);
}
