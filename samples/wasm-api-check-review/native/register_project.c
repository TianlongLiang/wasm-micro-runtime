/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* C21, C22, C23 and C27: runtime setup in the style of an embedded host.
 * Without a selector every part has the form that the checker accepts. */
#include <string.h>

#include "demo_native.h"

extern int demo_log_level;

#ifdef DEMO_LOG_BREAK
/* C22: a filtered level leaves the macro's own do-while with break. */
#define DEMO_LOG_ERR(fmt, ...)          \
    do {                                \
        if (demo_log_level < 1) {       \
            break;                      \
        }                               \
        demo_log(fmt, __VA_ARGS__);     \
    } while (0)
#else
#define DEMO_LOG_ERR(fmt, ...)          \
    do {                                \
        if (demo_log_level >= 1)        \
            demo_log(fmt, __VA_ARGS__); \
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

static bool demo_native_listed(const char *name, const NativeSymbol *list,
                               uint32_t count)
{
#if defined(DEMO_READER_ROW)
    /* C27: the row is named first. */
    for (uint32_t i = 0; i < count; i++) {
        const NativeSymbol *row = &list[i];

        if (strcmp(row->symbol, name) == 0)
            return true;
    }
#elif defined(DEMO_READER_WALK)
    /* C27: the parameter itself walks the table. */
    for (; count; count--, list++) {
        if (strcmp(list->symbol, name) == 0)
            return true;
    }
#else
    for (uint32_t i = 0; i < count; i++) {
        if (strcmp(list[i].symbol, name) == 0)
            return true;
    }
#endif
    return false;
}

/* Reports whether the named module provides a function of this name. */
bool demo_has_native(const char *module, const char *name)
{
    NativeSymbol *natives;
    uint32_t count;

#ifdef DEMO_LOOKUP_ROWS
    /* C21: each getter is called through the module table. */
    for (uint32_t i = 0; i < MOD_NUM; i++) {
        if (strcmp(module, modules[i].name) != 0)
            continue;
        count = modules[i].get_natives(&natives);
        if (demo_native_listed(name, natives, count))
            return true;
    }
    return false;
#else
    count = get_port_natives(&natives);
    if (strcmp(module, "port") == 0 && demo_native_listed(name, natives, count))
        return true;
    count = get_status_natives(&natives);
    return strcmp(module, "status") == 0
           && demo_native_listed(name, natives, count);
#endif
}

bool demo_board_init(void);

bool demo_register_natives(void)
{
    RuntimeInitArgs init_args;
    NativeSymbol *natives;
    uint32_t count;

    memset(&init_args, 0, sizeof(RuntimeInitArgs));
    init_args.mem_alloc_type = Alloc_With_System_Allocator;
#ifdef DEMO_INIT_CHECK
    /* C23: a failed check that is not a registration ends the setup. */
    if (!demo_board_init())
        return false;
#endif
    if (!wasm_runtime_full_init(&init_args)) {
        DEMO_LOG_ERR("cannot start the runtime (%d)", 1);
        return false;
    }
    for (uint32_t i = 0; i < MOD_NUM; i++) {
        const char *name = modules[i].name;

#ifdef DEMO_LOOP_TRACE
        /* C27: a trace line through the statement macro. */
        DEMO_LOG_ERR("registering %s", name);
#endif
        count = modules[i].get_natives(&natives);
#ifdef DEMO_LOOP_SKIP
        /* C27: an empty table is skipped with continue. */
        if (!count)
            continue;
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
