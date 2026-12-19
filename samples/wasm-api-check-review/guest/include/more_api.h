/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Guest API of the "more" module: raw Wasm imports and typed facades. */
#ifndef MORE_API_H
#define MORE_API_H

#include <stdint.h>

#include "more_types.h"

#define MORE_IMPORT(name) \
    __attribute__((import_module("more"), import_name("demo_app_more_" #name)))

/* A facade that forwards one typed pointer as an i32 offset. */
#define MORE_FACADE(name, type)                                       \
    MORE_IMPORT(name)                                                 \
    int32_t demo_more_##name(int32_t ptr);                            \
    static inline int demo_app_more_##name(type *ptr)                 \
    {                                                                 \
        return (int)demo_more_##name((int32_t)(uintptr_t)ptr);        \
    }

/* A facade that also passes the size of the pointee, for "(*~)i". */
#define MORE_FACADE_SIZED(name, type)                                 \
    MORE_IMPORT(name)                                                 \
    int32_t demo_more_##name(int32_t ptr, int32_t size);              \
    static inline int demo_app_more_##name(type *ptr)                 \
    {                                                                 \
        return (int)demo_more_##name((int32_t)(uintptr_t)ptr,         \
                                     (int32_t)sizeof(*ptr));          \
    }

/* The bytes have no record type on either side. */
MORE_IMPORT(copy)
int demo_app_more_copy(void *dst, const void *src, uint32_t size);

MORE_FACADE_SIZED(control, const demo_setup_t)
MORE_FACADE(pull, demo_frame_info_t)
MORE_FACADE_SIZED(swap, const demo_frame_info_t)
MORE_FACADE_SIZED(level, const demo_port_cfg_t)
MORE_FACADE_SIZED(load, const demo_frame_info_t)
MORE_FACADE_SIZED(fill, demo_frame_info_t)
MORE_FACADE_SIZED(sequence, const demo_seq_t)

#endif
