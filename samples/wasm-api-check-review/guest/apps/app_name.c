/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Minimal guest for the registration items. It imports one function. */
#include "port_api.h"

int app_main(void)
{
    demo_port_name_t name;

    return demo_app_port_get_name(&name);
}
