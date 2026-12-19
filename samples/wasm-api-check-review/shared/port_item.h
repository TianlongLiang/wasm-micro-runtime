/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Template. Define DEMO_ITEM_NAME and DEMO_ITEM_TYPE before each inclusion. */
typedef struct {
    struct {
        uint64_t stamp;
        DEMO_ITEM_TYPE value;
    } item;
    uint32_t count;
} DEMO_ITEM_NAME;

#undef DEMO_ITEM_NAME
#undef DEMO_ITEM_TYPE
