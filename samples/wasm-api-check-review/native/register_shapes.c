/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* C35: four more shapes of the function that registers the natives. Each
 * selector chooses one shape. Without a selector the function has a form
 * that the checker accepts. */
#include <string.h>

#include "demo_native.h"

bool demo_board_init(void);
bool demo_clock_init(void);
void demo_board_stop(void);

#if defined(DEMO_SHAPE_LABELS)
/* One label for the cleanup after a failure, one for the result. A board
 * step between the two registrations jumps to the cleanup. */
bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;
    bool ok = false;

    if (!demo_board_init())
        goto out;
    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        goto fail;
    if (!demo_clock_init())
        goto fail;
    count = get_status_natives(&natives);
    if (!wasm_runtime_register_natives("status", natives, count))
        goto fail;
    ok = true;
    goto out;
fail:
    demo_board_stop();
out:
    return ok;
}
#elif defined(DEMO_SHAPE_INT)
/* One exit label. The result is an integer that starts as an error. */
int demo_init_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;
    int ret = -1;

    if (!demo_board_init())
        goto out;
    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        goto out;
    count = get_status_natives(&natives);
    if (!wasm_runtime_register_natives("status", natives, count))
        goto out;
    ret = 0;
out:
    return ret;
}
#elif defined(DEMO_SHAPE_CHAIN)
/* Guarded steps, one of which is no registration. */
bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;
    bool ok = demo_board_init();

    if (ok) {
        ok = demo_clock_init();
    }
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
#elif defined(DEMO_SHAPE_CLEAR)
/* Initialization arguments in static storage, cleared before use. */
static RuntimeInitArgs init_args;

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    count = get_status_natives(&natives);
    if (!wasm_runtime_register_natives("status", natives, count))
        return false;
    memset(&init_args, 0, sizeof(init_args));
    count = get_port_natives(&natives);
    init_args.native_module_name = "port";
    init_args.native_symbols = natives;
    init_args.n_native_symbols = count;
    return wasm_runtime_full_init(&init_args);
}
#else
bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    if (!demo_board_init())
        return false;
    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        return false;
    count = get_status_natives(&natives);
    return wasm_runtime_register_natives("status", natives, count);
}
#endif
