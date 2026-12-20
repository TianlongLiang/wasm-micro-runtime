/*
 * Copyright (C) 2019 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "wasm_export.h"
#include "bh_read_file.h"

extern NativeSymbol *
get_native_symbols(int *count);

static int
run_module(const char *path)
{
    static char runtime_heap[512 * 1024];
    RuntimeInitArgs init = { 0 };
    wasm_module_t module = NULL;
    wasm_module_inst_t instance = NULL;
    wasm_exec_env_t env = NULL;
    wasm_function_inst_t function;
    char *buffer = NULL, error[128];
    uint32_t size, result[1] = { 0 };
    int count, status = EXIT_FAILURE;

    init.mem_alloc_type = Alloc_With_Pool;
    init.mem_alloc_option.pool.heap_buf = runtime_heap;
    init.mem_alloc_option.pool.heap_size = sizeof(runtime_heap);
    init.native_symbols = get_native_symbols(&count);
    init.n_native_symbols = count;
    init.native_module_name = "env";
    if (!wasm_runtime_full_init(&init)) {
        fprintf(stderr, "WAMR init failed\n");
        return EXIT_FAILURE;
    }
    buffer = bh_read_file_to_buffer(path, &size);
    if (!buffer) {
        fprintf(stderr, "Cannot read %s\n", path);
        goto cleanup;
    }
    module = wasm_runtime_load((uint8_t *)buffer, size, error, sizeof(error));
    if (!module)
        goto runtime_error;
    instance =
        wasm_runtime_instantiate(module, 8192, 8192, error, sizeof(error));
    if (!instance)
        goto runtime_error;
    env = wasm_runtime_create_exec_env(instance, 8192);
    function = wasm_runtime_lookup_function(instance, "run");
    if (!env || !function) {
        fprintf(stderr, "Missing execution environment or run() export\n");
        goto cleanup;
    }
    if (!wasm_runtime_call_wasm(env, function, 0, result)) {
        fprintf(stderr, "Call failed: %s\n",
                wasm_runtime_get_exception(instance));
        goto cleanup;
    }
    printf("\nrun() returned: %d (%s)\n", (int)result[0],
           result[0] ? "FAIL" : "PASS");
    status = EXIT_SUCCESS;
    goto cleanup;

runtime_error:
    fprintf(stderr, "Runtime error: %s\n", error);
cleanup:
    if (env)
        wasm_runtime_destroy_exec_env(env);
    if (instance)
        wasm_runtime_deinstantiate(instance);
    if (module)
        wasm_runtime_unload(module);
    if (buffer)
        BH_FREE(buffer);
    wasm_runtime_destroy();
    return status;
}

int
main(int argc, char *argv[])
{
    if (argc != 3 || strcmp(argv[1], "-f")) {
        printf("Usage: %s -f module.wasm\n", argv[0]);
        return argc == 2 && !strcmp(argv[1], "-h") ? EXIT_SUCCESS
                                                   : EXIT_FAILURE;
    }
    return run_module(argv[2]);
}
