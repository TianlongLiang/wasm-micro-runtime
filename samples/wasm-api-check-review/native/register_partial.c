/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* C25: the "status" registration is plain. The "port" table is registered
 * with a count that is known only at run time. */
#include "demo_native.h"

uint32_t demo_port_limit(void);

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    count = get_status_natives(&natives);
    if (!wasm_runtime_register_natives("status", natives, count))
        return false;
    count = get_port_natives(&natives);
    if (count > demo_port_limit())
        count = demo_port_limit();
    return wasm_runtime_register_natives("port", natives, count);
}
