/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* V7: one table entry is replaced before the table is registered. */
#include "port_v2.h"

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count = get_port_natives(&natives);
#ifdef DEMO_CONTROL
    /* The form that the checker detects. */
    natives[0].func_ptr = (void *)port_get_name_v2;
#else
    /* Entry 0 is demo_app_port_get_name. */
    NativeSymbol *entry = &natives[0];

    entry->func_ptr = (void *)port_get_name_v2;
#endif
    if (!wasm_runtime_register_natives("port", natives, count))
        return false;
    count = get_status_natives(&natives);
    return wasm_runtime_register_natives("status", natives, count);
}
