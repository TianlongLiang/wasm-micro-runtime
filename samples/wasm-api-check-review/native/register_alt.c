/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* V30: two boards register two tables for the same module. The checker
 * cannot resolve either call, and a reviewed statement can name each one.
 * With -DDEMO_CONTROL only the current table is registered, for the board
 * that has it. */
#include "port_v2.h"

bool demo_legacy_board(void);

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    count = get_status_natives(&natives);
    if (!wasm_runtime_register_natives("status", natives, count))
        return false;
#ifdef DEMO_CONTROL
    if (!demo_legacy_board()) {
        count = get_port_natives(&natives);
        if (!wasm_runtime_register_natives("port", natives, count))
            return false;
    }
#else
    if (demo_legacy_board()) {
        /* The older table. Its get_name fills in another record. */
        if (!wasm_runtime_register_natives("port", port_natives_v2, 1))
            return false;
    }
    else {
        count = get_port_natives(&natives);
        if (!wasm_runtime_register_natives("port", natives, count))
            return false;
    }
#endif
    return true;
}
