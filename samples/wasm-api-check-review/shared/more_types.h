/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Records of the "more" module that the guest and the native library both
 * include. */
#ifndef MORE_TYPES_H
#define MORE_TYPES_H

#include <stdint.h>

#include "port_types.h"

/* Passed to demo_app_more_sequence. */
typedef struct {
    uint32_t count;
    demo_op_t ops[4];
} demo_seq_t;

#endif
