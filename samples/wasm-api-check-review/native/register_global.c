/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* V10: the table and the count are kept in file-scope variables. */
#include "port_v2.h"

/* The legacy driver is the default. */
static NativeSymbol *port_table = port_natives_v2;
static uint32_t port_count = 1;

/* Only boards with the current driver call this before registering. */
void demo_select_current_port(void)
{
    port_count = get_port_natives(&port_table);
}

bool demo_register_natives(void)
{
    return wasm_runtime_register_natives("port", port_table, port_count);
}
