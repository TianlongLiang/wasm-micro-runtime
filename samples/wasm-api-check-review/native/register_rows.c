/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* V24 and V28: a lookup helper that returns a table row, and a registration
 * helper that is not part of the database. */
#include <stdlib.h>
#include <string.h>

#include "port_v2.h"

#if defined(DEMO_OWNER_HELPER) && defined(DEMO_CONTROL)
/* The form that the checker resolves: the helper forwards its operands. */
static bool demo_register_table(const char *owner, NativeSymbol *table,
                                uint32_t count)
{
    return wasm_runtime_register_natives(owner, table, count);
}
#elif defined(DEMO_OWNER_HELPER)
/* V28: the helper has no definition in the database. Its first argument is
 * a label for its log lines. The helper chooses the module name itself. */
bool demo_register_table(const char *owner, NativeSymbol *table,
                         uint32_t count);
#else
#ifdef DEMO_ROW_SEARCH
static int demo_symbol_cmp(const void *key, const void *row)
{
    return strcmp((const char *)key, ((const NativeSymbol *)row)->symbol);
}
#endif

/* Returns the row of the named function in the "port" table. */
static NativeSymbol *demo_find_native(const char *name)
{
    NativeSymbol *natives;
    uint32_t count = get_port_natives(&natives);

#ifdef DEMO_ROW_SEARCH
    return bsearch(name, natives, count, sizeof(NativeSymbol),
                   demo_symbol_cmp);
#else
    for (uint32_t i = 0; i < count; i++) {
        if (strcmp(natives[i].symbol, name) == 0)
            return &natives[i];
    }
    return NULL;
#endif
}

/* V24: the caller replaces the wrapper through the returned row. */
bool demo_use_legacy_name(void)
{
    NativeSymbol *row = demo_find_native("demo_app_port_get_name");

    if (!row)
        return false;
#ifndef DEMO_CONTROL
    row->func_ptr = (void *)port_get_name_v2;
#endif
    return true;
}
#endif

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count = get_port_natives(&natives);

    if (!wasm_runtime_register_natives("port", natives, count))
        return false;
    count = get_status_natives(&natives);
#ifdef DEMO_OWNER_HELPER
    if (!wasm_runtime_register_natives("status", natives, count))
        return false;
    return demo_register_table("legacy", port_natives_v2, 1);
#else
    return wasm_runtime_register_natives("status", natives, count);
#endif
}
