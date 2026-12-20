/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* G1: registrations that the checker cannot resolve, each run with two
 * reviewed statements, one for "port" and one for "status". Without a
 * selector every module has its own call, and the statements apply. */
#include "demo_native.h"

bool demo_board_init(void);
uint32_t demo_board_count(const char *module);

#if defined(DEMO_STATED_LOOP)
/* One call in a loop registers both modules. The loop runs from the last
 * row to the first, a form that the loop rule does not cover. */
enum { MOD_PORT, MOD_STATUS, MOD_NUM };

static const struct {
    const char *name;
    uint32_t (*get_natives)(NativeSymbol **natives);
} modules[MOD_NUM] = {
    [MOD_PORT] = { "port", get_port_natives },
    [MOD_STATUS] = { "status", get_status_natives },
};

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    for (uint32_t i = MOD_NUM; i-- > 0;) {
        count = modules[i].get_natives(&natives);
        if (!wasm_runtime_register_natives(modules[i].name, natives, count))
            return false;
    }
    return true;
}
#elif defined(DEMO_STATED_HELPER)
/* The project's own registration function runs a board step first, so it
 * is no plain forwarder. One call inside it registers both modules. */
static bool demo_register_table(const char *module, NativeSymbol *table,
                                uint32_t count)
{
    if (!demo_board_init())
        return false;
    return wasm_runtime_register_natives(module, table, count);
}

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    count = get_port_natives(&natives);
    if (!demo_register_table("port", natives, count))
        return false;
    count = get_status_natives(&natives);
    return demo_register_table("status", natives, count);
}
#else
/* Each module has its own call. The board supplies the counts. */
bool demo_register_natives(void)
{
    NativeSymbol *natives;

    get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives,
                                       demo_board_count("port")))
        return false;
    get_status_natives(&natives);
    return wasm_runtime_register_natives("status", natives,
                                         demo_board_count("status"));
}
#endif
