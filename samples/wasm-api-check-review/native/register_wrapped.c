/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* V15: the "port" table is registered by a prebuilt library, reached through
 * a wrapper that fixes the module name. */
#include "demo_native.h"

/* Provided by a prebuilt board support library. */
bool sdk_register_module(const char *name, NativeSymbol *natives,
                         uint32_t count);

static bool add_port(NativeSymbol *natives, uint32_t count)
{
    return sdk_register_module("port", natives, count);
}

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count = get_port_natives(&natives);

    if (!add_port(natives, count))
        return false;
    count = get_status_natives(&natives);
    return wasm_runtime_register_natives("status", natives, count);
}
