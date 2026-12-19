/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* C13 and C18: one loop registers every row of a constant module table. */
#include "demo_native.h"

extern int demo_log_level;

/* A logging macro in the style of an RTOS. It checks the format string at
 * compile time with one term per character position, here 128 of them. */
#define DEMO_P_AT(fmt, i) \
    ((sizeof(fmt) > (i) + 1 && (fmt)[i] == '%' && (fmt)[(i) + 1] == 'p') ? 1 : 0)
#define DEMO_P_8(fmt, i)                                                  \
    DEMO_P_AT(fmt, i) + DEMO_P_AT(fmt, (i) + 1) + DEMO_P_AT(fmt, (i) + 2) \
        + DEMO_P_AT(fmt, (i) + 3) + DEMO_P_AT(fmt, (i) + 4)               \
        + DEMO_P_AT(fmt, (i) + 5) + DEMO_P_AT(fmt, (i) + 6)               \
        + DEMO_P_AT(fmt, (i) + 7)
#define DEMO_P_32(fmt, i)                                              \
    DEMO_P_8(fmt, i) + DEMO_P_8(fmt, (i) + 8) + DEMO_P_8(fmt, (i) + 16) \
        + DEMO_P_8(fmt, (i) + 24)
#define DEMO_P_COUNT(fmt)                                                 \
    (DEMO_P_32(fmt, 0) + DEMO_P_32(fmt, 32) + DEMO_P_32(fmt, 64) \
     + DEMO_P_32(fmt, 96))

#ifdef DEMO_LOG_SHORT
#define DEMO_LOG_ERR(fmt, ...)             \
    do {                                   \
        if (demo_log_level >= 1)           \
            demo_log(fmt, __VA_ARGS__);    \
    } while (0)
#else
#define DEMO_LOG_ERR(fmt, ...)                         \
    do {                                               \
        _Bool no_pointer = DEMO_P_COUNT(fmt) == 0;     \
        if (demo_log_level >= 1 && no_pointer)         \
            demo_log(fmt, __VA_ARGS__);                \
    } while (0)
#endif

enum { MOD_PORT, MOD_STATUS, MOD_NUM };

struct demo_module {
    const char *name;
    uint32_t (*get_natives)(NativeSymbol **natives);
};

static const struct demo_module modules[MOD_NUM] = {
    [MOD_PORT] = { "port", get_port_natives },
    [MOD_STATUS] = { "status", get_status_natives },
};

bool demo_register_natives(void)
{
    NativeSymbol *natives;
    uint32_t count;

    for (uint32_t i = 0; i < MOD_NUM; i++) {
#if defined(DEMO_LOOP_ROW)
        /* C18: the row is named first. */
        const struct demo_module *module = &modules[i];
        const char *name = module->name;

        count = module->get_natives(&natives);
#elif defined(DEMO_LOOP_TRACE)
        /* C18: a trace line precedes the registration. */
        const char *name = modules[i].name;

        demo_log("registering %s", name);
        count = modules[i].get_natives(&natives);
#else
        const char *name = modules[i].name;

        count = modules[i].get_natives(&natives);
#endif
        if (count && !wasm_runtime_register_natives(name, natives, count)) {
            DEMO_LOG_ERR("cannot register %s", name);
            goto fail;
        }
    }
    return true;
fail:
    wasm_runtime_destroy();
    return false;
}
