/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* C32: further shapes of the function that registers the natives. Each
 * selector chooses one shape. Without a selector the function has a form
 * that the checker accepts. */
#include "demo_native.h"

bool demo_board_init(void);

enum { MOD_PORT, MOD_STATUS, MOD_NUM };

struct demo_module {
    const char *name;
    uint32_t (*get_natives)(NativeSymbol **natives);
};

#if defined(DEMO_SETUP_ROWS_MUTABLE)
/* The module table is not declared const. Nothing writes to it. */
static struct demo_module modules[MOD_NUM] = {
    [MOD_PORT] = { "port", get_port_natives },
    [MOD_STATUS] = { "status", get_status_natives },
};
#define MOD_ROWS MOD_NUM
#elif defined(DEMO_SETUP_ROWS_OPTIONAL)
/* The last row is a module without natives in this build. */
static const struct demo_module modules[MOD_NUM + 1] = {
    [MOD_PORT] = { "port", get_port_natives },
    [MOD_STATUS] = { "status", get_status_natives },
    [MOD_NUM] = { "spare", NULL },
};
#define MOD_ROWS (MOD_NUM + 1)
#else
static const struct demo_module modules[MOD_NUM] = {
    [MOD_PORT] = { "port", get_port_natives },
    [MOD_STATUS] = { "status", get_status_natives },
};
#define MOD_ROWS MOD_NUM
#endif

#if defined(DEMO_SETUP_ONCE_INT)
/* A guard against a second call, in a function that returns 0 for success. */
static bool registered;

int demo_init_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    if (registered)
        return 0;
    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        return -1;
    count = get_status_natives(&natives);
    if (!wasm_runtime_register_natives("status", natives, count))
        return -1;
    registered = true;
    return 0;
}
#elif defined(DEMO_SETUP_OUT_VAR)
/* One exit label. The result is a variable. */
bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;
    bool ok = false;

    if (!demo_board_init())
        goto out;
    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        goto out;
    count = get_status_natives(&natives);
    if (!wasm_runtime_register_natives("status", natives, count))
        goto out;
    ok = true;
out:
    demo_log("natives registered: %d", (int)ok);
    return ok;
}
#elif defined(DEMO_SETUP_SINGLE)
/* One return statement. Each step runs only if the previous one passed. */
bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;
    bool ok = demo_board_init();

    if (ok) {
        count = get_port_natives(&natives);
        ok = wasm_runtime_register_natives("port", natives, count);
    }
    if (ok) {
        count = get_status_natives(&natives);
        ok = wasm_runtime_register_natives("status", natives, count);
    }
    return ok;
}
#elif defined(DEMO_SETUP_NULL)
/* The setup returns a handle, or NULL when a step fails. */
static int demo_handle;

void *demo_runtime_start(void)
{
    NativeSymbol *natives;
    uint32_t count;

    if (!demo_board_init())
        return NULL;
    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        return NULL;
    count = get_status_natives(&natives);
    if (!wasm_runtime_register_natives("status", natives, count))
        return NULL;
    return &demo_handle;
}
#elif defined(DEMO_SETUP_VOID)
/* A thread entry function. It has no result to report a failure with. */
void demo_runtime_main(void *arg)
{
    NativeSymbol *natives;
    uint32_t count;

    if (!wasm_runtime_init()) {
        demo_log("cannot start the runtime (%d)", 1);
        return;
    }
    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        return;
    count = get_status_natives(&natives);
    if (!wasm_runtime_register_natives("status", natives, count))
        return;
}
#elif defined(DEMO_SETUP_RESULT)
/* The result of each registration is stored before it is tested. */
bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    for (uint32_t i = 0; i < MOD_ROWS; i++) {
        bool ok;

        count = modules[i].get_natives(&natives);
        ok = wasm_runtime_register_natives(modules[i].name, natives, count);
        if (!ok)
            return false;
    }
    return true;
}
#else
bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    for (uint32_t i = 0; i < MOD_ROWS; i++) {
#ifdef DEMO_SETUP_ROWS_OPTIONAL
        if (!modules[i].get_natives)
            continue;
#endif
        count = modules[i].get_natives(&natives);
        if (!wasm_runtime_register_natives(modules[i].name, natives, count))
            return false;
    }
    return true;
}
#endif
