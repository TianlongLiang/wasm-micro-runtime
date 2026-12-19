/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* The buffer check helper and the native service of the "port" module. */
#include "demo_native.h"
#include "svc_types.h"

#ifdef DEMO_LOG_DEFERRED
#include <stdarg.h>

extern int demo_log_level;

/* A deferred logging macro in the style of an RTOS. Tagged arguments go to
 * an inline function that forwards them. A printf-style function that does
 * nothing checks the format. */
void demo_log_vcreate(int level, const char *fmt, va_list args);

static inline void demo_log_create(int level, const char *fmt, ...)
{
    va_list args;

    va_start(args, fmt);
    demo_log_vcreate(level, fmt, args);
    va_end(args);
}

static inline __attribute__((format(printf, 1, 2))) void
demo_log_check(const char *fmt, ...)
{
    (void)fmt;
}

#define DEMO_LOG_ARG(x) _Generic((x), unsigned int : 2, default : 1), (x)
#define DEMO_LOG_DEFER(fmt, a, b)                                     \
    do {                                                              \
        if (demo_log_level < 1) {                                     \
            break;                                                    \
        }                                                             \
        demo_log_create(1, fmt, DEMO_LOG_ARG(a), DEMO_LOG_ARG(b), 0); \
        if (0) {                                                      \
            demo_log_check(fmt, a, b);                                \
        }                                                             \
    } while (0)
#endif

/* Wraps the runtime's check of a buffer argument and reports a failure. */
bool demo_buf_ok(wasm_exec_env_t exec_env, const void *ptr, uint32_t size)
{
    if (!ptr
        || !wasm_runtime_validate_native_addr(
            wasm_runtime_get_module_inst(exec_env), (void *)ptr, size)) {
#if defined(DEMO_CONTROL)
        demo_log("invalid buffer of %u bytes", size);
#elif defined(DEMO_LOG_DEFERRED)
        /* V19 control: the same message through the deferred macro. */
        DEMO_LOG_DEFER("invalid buffer %p of %u bytes", ptr,
                       (unsigned int)size);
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
