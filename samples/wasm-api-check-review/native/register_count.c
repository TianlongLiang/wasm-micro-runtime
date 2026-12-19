/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* V8: the count of a table with a terminator row is adjusted in place. */
#include "port_v2.h"

static int port_reset(wasm_exec_env_t exec_env)
{
    return 0;
}

/* Registered after the default table, so its entries take precedence. */
static NativeSymbol override_natives[] = {
    { "demo_app_port_reset", port_reset, "()i", NULL },
    { "demo_app_port_get_name", port_get_name_v2, "(*)i", NULL },
    { NULL, NULL, NULL, NULL }, /* terminator */
};

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count = get_port_natives(&natives);

    if (!wasm_runtime_register_natives("port", natives, count))
        return false;
#ifdef DEMO_CONTROL
    count = sizeof(override_natives) / sizeof(override_natives[0]) - 1;
#else
    count = sizeof(override_natives) / sizeof(override_natives[0]);
    count -= 1; /* without the terminator */
#endif
    return wasm_runtime_register_natives("port", override_natives, count);
}
