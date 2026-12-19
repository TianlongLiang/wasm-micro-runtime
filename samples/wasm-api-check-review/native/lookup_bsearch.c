/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* C20: a runtime resolves an import with a binary search over a registered
 * table. The C library declares bsearch without an inline body here, which
 * is the usual case outside optimized glibc builds. */
#include <stdlib.h>
#include <string.h>

#include "demo_native.h"

#ifndef DEMO_CONTROL
static int demo_symbol_cmp(const void *a, const void *b)
{
    return strcmp(((const NativeSymbol *)a)->symbol,
                  ((const NativeSymbol *)b)->symbol);
}
#endif

void *demo_resolve(NativeSymbol *natives, uint32_t count, const char *name)
{
#ifdef DEMO_CONTROL
    /* The form that the checker accepts: a linear search. */
    for (uint32_t i = 0; i < count; i++) {
        if (strcmp(natives[i].symbol, name) == 0)
            return natives[i].func_ptr;
    }
    return NULL;
#else
    NativeSymbol key = { 0 };
    const NativeSymbol *found;

    key.symbol = name;
    found = bsearch(&key, natives, count, sizeof(NativeSymbol),
                    demo_symbol_cmp);
    return found ? found->func_ptr : NULL;
#endif
}
