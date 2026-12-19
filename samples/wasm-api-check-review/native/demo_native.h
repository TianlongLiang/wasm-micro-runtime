/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#ifndef DEMO_NATIVE_H
#define DEMO_NATIVE_H

#include <stdbool.h>
#include <stdint.h>

#include "wasm_export.h"

void demo_log(const char *fmt, ...);

bool demo_buf_ok(wasm_exec_env_t exec_env, const void *ptr, uint32_t size);

uint32_t get_port_natives(NativeSymbol **natives);
uint32_t get_status_natives(NativeSymbol **natives);

bool demo_register_natives(void);

#endif
