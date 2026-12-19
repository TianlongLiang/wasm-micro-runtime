/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* V11: an early return decides whether the second registration runs. */
#include "port_v2.h"

bool demo_legacy_board(void);

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    /* Legacy implementation of demo_app_port_get_name. */
    if (!wasm_runtime_register_natives("port", port_natives_v2, 1))
        return false;
    if (demo_legacy_board())
        return true;
    /* Current boards replace it. */
    count = get_port_natives(&natives);
    return wasm_runtime_register_natives("port", natives, count);
}
