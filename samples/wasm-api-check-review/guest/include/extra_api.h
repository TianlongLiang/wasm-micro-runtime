/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Guest API of the "extra" module: raw Wasm imports and typed facades. */
#ifndef EXTRA_API_H
#define EXTRA_API_H

#include <stdint.h>

#include "extra_types.h"

#define EXTRA_IMPORT(name) \
    __attribute__((import_module("extra"), import_name("demo_app_extra_" #name)))

/* A facade that forwards one typed pointer as an i32 offset. */
#define EXTRA_FACADE(name, type)                                      \
    EXTRA_IMPORT(name)                                                \
    int32_t demo_extra_##name(int32_t ptr);                           \
    static inline int demo_app_extra_##name(type *ptr)                \
    {                                                                 \
        return (int)demo_extra_##name((int32_t)(uintptr_t)ptr);       \
    }

/* A facade that also passes the size of the pointee, for "(*~)i". */
#define EXTRA_FACADE_SIZED(name, type)                                \
    EXTRA_IMPORT(name)                                                \
    int32_t demo_extra_##name(int32_t ptr, int32_t size);             \
    static inline int demo_app_extra_##name(type *ptr)                \
    {                                                                 \
        return (int)demo_extra_##name((int32_t)(uintptr_t)ptr,        \
                                      (int32_t)sizeof(*ptr));         \
    }

/* The guest passes bytes and their length. */
EXTRA_IMPORT(head)
int demo_app_extra_head(const uint8_t *data, uint32_t len);

EXTRA_FACADE_SIZED(prefix, const demo_packet_t)
EXTRA_FACADE(levels, const demo_table_t)
EXTRA_FACADE_SIZED(scan, demo_stats_t)
EXTRA_FACADE(trace, const demo_frame_info_t)
EXTRA_FACADE_SIZED(note, const demo_frame_info_t)
EXTRA_FACADE_SIZED(both, const demo_frame_info_t)
EXTRA_FACADE_SIZED(keep, const demo_frame_info_t)
EXTRA_FACADE_SIZED(twice, const demo_job_t)
EXTRA_FACADE(word, const uint32_t)
EXTRA_FACADE_SIZED(slot, const demo_frame_info_t)

#endif
