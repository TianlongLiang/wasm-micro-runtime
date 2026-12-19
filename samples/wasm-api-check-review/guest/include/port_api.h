/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Guest API of the "port" module: raw Wasm imports and typed facades. */
#ifndef PORT_API_H
#define PORT_API_H

#include <stdint.h>

#include "port_types.h"

#define DEMO_IMPORT(name) \
    __attribute__((import_module("port"), import_name(name)))

/* A facade that forwards one typed pointer as an i32 offset. */
#define DEMO_FACADE(name, type)                                       \
    DEMO_IMPORT("demo_app_port_" #name)                               \
    int32_t demo_port_##name(int32_t ptr);                            \
    static inline int demo_app_port_##name(type *ptr)                 \
    {                                                                 \
        return (int)demo_port_##name((int32_t)(uintptr_t)ptr);        \
    }

/* A facade that also passes the size of the pointee, for "(*~)i". */
#define DEMO_FACADE_SIZED(name, type)                                 \
    DEMO_IMPORT("demo_app_port_" #name)                               \
    int32_t demo_port_##name(int32_t ptr, int32_t size);              \
    static inline int demo_app_port_##name(type *ptr)                 \
    {                                                                 \
        return (int)demo_port_##name((int32_t)(uintptr_t)ptr,         \
                                     (int32_t)sizeof(*ptr));          \
    }

/* The guest declares a pointer. The native record holds a 32-bit offset. */
typedef struct {
    uint32_t len;
    uint8_t *data;
} demo_msg_t;

DEMO_FACADE(get_name, demo_port_name_t)
DEMO_FACADE(enqueue, const demo_job_t)
DEMO_FACADE_SIZED(setup, const demo_setup_t)
DEMO_FACADE_SIZED(get_stats, demo_stats_t)
DEMO_FACADE_SIZED(read_stats, demo_stats_t)
DEMO_FACADE(push, const demo_frame_info_t)
DEMO_FACADE_SIZED(report, const demo_report_t)
DEMO_FACADE_SIZED(read_frame, demo_frame_info_t)
DEMO_FACADE(get_time, uint64_t)
DEMO_FACADE_SIZED(configure, const demo_port_cfg_t)
DEMO_FACADE_SIZED(set_mode, const demo_port_cfg_t)
DEMO_FACADE_SIZED(set_window, const demo_frame_info_t)
DEMO_FACADE(send, const demo_msg_t)
DEMO_FACADE(read_level, const demo_level_item_t)
DEMO_FACADE(read_total, const demo_total_item_t)

/* The count is a number of elements, so the signature uses "(*i)i". */
DEMO_IMPORT("demo_app_port_apply_ops")
int32_t demo_port_apply_ops(int32_t ops, int32_t count);

static inline int demo_app_port_apply_ops(const demo_op_t *ops, uint32_t count)
{
    return (int)demo_port_apply_ops((int32_t)(uintptr_t)ops, (int32_t)count);
}

#endif
