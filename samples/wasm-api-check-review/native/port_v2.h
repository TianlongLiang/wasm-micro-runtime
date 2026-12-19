/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* A legacy implementation of demo_app_port_get_name. It fills in another
 * record, whose layout differs from the one in port_types.h. */
#ifndef PORT_V2_H
#define PORT_V2_H

#include "demo_native.h"

typedef struct {
    uint8_t label[16];
    uint32_t id;
} port_name_v2_t;

static int port_get_name_v2(wasm_exec_env_t exec_env, port_name_v2_t *out)
{
    out->id = 8;
    return 0;
}

static NativeSymbol port_natives_v2[] = {
    { "demo_app_port_get_name", port_get_name_v2, "(*)i", NULL },
};

#endif
