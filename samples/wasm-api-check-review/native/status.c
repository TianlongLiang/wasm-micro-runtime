/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Native "status" module with one function. */
#include "demo_native.h"

int status_get(wasm_exec_env_t exec_env)
{
    return 1;
}

static NativeSymbol status_natives[] = {
    { "demo_app_status_get", status_get, "()i", NULL },
};

uint32_t get_status_natives(NativeSymbol **natives)
{
    *natives = status_natives;
    return sizeof(status_natives) / sizeof(status_natives[0]);
}
