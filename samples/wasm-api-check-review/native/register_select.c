/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* V9: getters return the table and the count through two parameters. The
 * second getter call is conditional. */
#include "port_types.h"
#include "port_v2.h"

int port_get_name(wasm_exec_env_t exec_env, demo_port_name_t *out);
bool demo_legacy_board(void);

static NativeSymbol name_natives[] = {
    { "demo_app_port_get_name", port_get_name, "(*)i", NULL },
};

static void get_current_name(NativeSymbol **natives, uint32_t *count)
{
    *natives = name_natives;
    *count = 1;
}

static void get_legacy_name(NativeSymbol **natives, uint32_t *count)
{
    *natives = port_natives_v2;
    *count = 1;
}

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    get_legacy_name(&natives, &count);
    if (!demo_legacy_board())
        get_current_name(&natives, &count);
    return wasm_runtime_register_natives("port", natives, count);
}
