/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Guest declarations of the "next" module, used by the fourth review. */
#ifndef NEXT_API_H
#define NEXT_API_H

#include <stdint.h>

#include "port_types.h"

#define NEXT_IMPORT(name) \
    __attribute__((import_module("next"), import_name("demo_app_next_" #name)))

#define NEXT_FACADE(name, type)                                       \
    NEXT_IMPORT(name)                                                 \
    int32_t demo_next_##name(int32_t ptr);                            \
    static inline int demo_app_next_##name(type *ptr)                 \
    {                                                                 \
        return (int)demo_next_##name((int32_t)(uintptr_t)ptr);        \
    }

#define NEXT_FACADE_SIZED(name, type)                                 \
    NEXT_IMPORT(name)                                                 \
    int32_t demo_next_##name(int32_t ptr, int32_t size);              \
    static inline int demo_app_next_##name(type *ptr)                 \
    {                                                                 \
        return (int)demo_next_##name((int32_t)(uintptr_t)ptr,         \
                                     (int32_t)sizeof(*ptr));          \
    }

/* Eight 32-bit counters, passed as bytes. */
typedef struct {
    uint32_t bins[8];
} demo_hist_t;

NEXT_IMPORT(hist)
int demo_app_next_hist(const void *data, uint32_t size);

NEXT_IMPORT(samples)
int demo_app_next_samples(const uint8_t *data, uint32_t len);

NEXT_FACADE_SIZED(checked, const demo_frame_info_t)
NEXT_FACADE_SIZED(fill, demo_stats_t)
NEXT_FACADE(words, const uint32_t)
NEXT_FACADE(same, const demo_frame_info_t)
NEXT_FACADE(ctl, const demo_frame_info_t)
NEXT_FACADE(post, const demo_frame_info_t)

#endif
