/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* C19: two more ways to pass a named table to the registration. */
#include "demo_native.h"
#include "port_types.h"

int port_get_name(wasm_exec_env_t exec_env, demo_port_name_t *out);
int status_get(wasm_exec_env_t exec_env);

static NativeSymbol name_natives[] = {
    { "demo_app_port_get_name", port_get_name, "(*)i", NULL },
};

#ifdef DEMO_REUSE_POINTER
static NativeSymbol state_natives[] = {
    { "demo_app_status_get", status_get, "()i", NULL },
};

/* One local pointer names both tables in turn. */
bool demo_register_natives(void)
{
    NativeSymbol *natives = name_natives;

    if (!wasm_runtime_register_natives("port", natives, 1))
        return false;
    natives = state_natives;
    return wasm_runtime_register_natives("status", natives, 1);
}
#else
/* The getter returns a status code and writes both outputs. */
static int get_name_natives(NativeSymbol **natives, uint32_t *count)
{
    *natives = name_natives;
    *count = sizeof(name_natives) / sizeof(name_natives[0]);
    return 0;
}

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    if (get_name_natives(&natives, &count) != 0)
        return false;
    return wasm_runtime_register_natives("port", natives, count);
}
#endif
