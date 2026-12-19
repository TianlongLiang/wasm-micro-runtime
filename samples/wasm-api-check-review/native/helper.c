/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* The buffer check helper and the native service of the "port" module. */
#include "demo_native.h"
#include "svc_types.h"

/* Wraps the runtime's check of a buffer argument and reports a failure. */
bool demo_buf_ok(wasm_exec_env_t exec_env, const void *ptr, uint32_t size)
{
    if (!ptr
        || !wasm_runtime_validate_native_addr(
            wasm_runtime_get_module_inst(exec_env), (void *)ptr, size)) {
#ifdef DEMO_CONTROL
        demo_log("invalid buffer of %u bytes", size);
#else
        /* C14: the message prints the pointer. The pointee is not used. */
        demo_log("invalid buffer %p of %u bytes", ptr, size);
#endif
        return false;
    }
    return true;
}

int svc_enqueue(const svc_job_t *job)
{
    return job->input_size <= job->output_size ? 0 : -1;
}

int svc_apply_ops(const demo_op_t *ops, uint32_t count)
{
    return count ? ops[count - 1].value : 0;
}

int svc_setup(const svc_setup_t *setup)
{
    return (int)setup->ae.gain;
}

/* V18: the helper translates the embedded offset. */
int svc_send(wasm_module_inst_t inst, const svc_msg_t *msg)
{
    const uint8_t *data = wasm_runtime_addr_app_to_native(inst, msg->data);

    return data && msg->len ? data[0] : -1;
}
