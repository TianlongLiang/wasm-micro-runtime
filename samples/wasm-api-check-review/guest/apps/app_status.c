/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Minimal guest for C25. It imports one function of the "status" module. */
#include <stdint.h>

__attribute__((import_module("status"), import_name("demo_app_status_get")))
int32_t demo_app_status_get(void);

int app_main(void)
{
    return demo_app_status_get();
}
