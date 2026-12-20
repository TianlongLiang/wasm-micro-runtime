/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Records of the "extra" module that the guest and the native library both
 * include. */
#ifndef EXTRA_TYPES_H
#define EXTRA_TYPES_H

#include <stdint.h>

#include "port_types.h"

/* The header of every packet. */
typedef struct {
    uint16_t kind;
    uint16_t length;
} demo_head_t;

/* Passed to demo_app_extra_prefix. The header is its first member. */
typedef struct {
    demo_head_t head;
    uint32_t body[4];
} demo_packet_t;

/* Passed to demo_app_extra_levels. */
typedef struct {
    uint32_t count;
    uint16_t levels[4];
} demo_table_t;

#endif
