/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Registers the "extra" module after the two tables of register_direct.c. */
#include "demo_native.h"

uint32_t get_extra_natives(NativeSymbol **natives);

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
    count = get_extra_natives(&natives);
    return wasm_runtime_register_natives("extra", natives, count);
}
