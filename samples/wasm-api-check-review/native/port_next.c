/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Native "next" module. Each wrapper shows one item of the fourth review.
 * Build with -DDEMO_CONTROL for the form that the checker already handles. */
#include <stdarg.h>
#include <stdint.h>
#include <string.h>

#include "demo_native.h"
#include "port_types.h"
#include "svc_types.h"

/* Passes a value on as bytes. Not part of the database. */
int svc_publish(int source, const void *value, uint32_t size);

/* C33: bytes on both sides. The wrapper checks the size and copies the
 * bytes into 64-bit storage, which it passes on as bytes. */
int next_hist(wasm_exec_env_t exec_env, const void *data, uint32_t size)
{
#ifdef DEMO_CONTROL
    uint8_t value[32] = { 0 };
#else
    uint64_t value[4] = { 0 };
#endif

    if (!data || size != sizeof(value))
        return -1;
    memcpy(value, data, size);
    return svc_publish(1, value, sizeof(value));
}

/* C33: bytes on both sides, copied into 16-bit storage with a bounded
 * length. */
int next_samples(wasm_exec_env_t exec_env, const uint8_t *data, uint32_t len)
{
#ifdef DEMO_CONTROL
    uint8_t samples[16];
#else
    uint16_t samples[8];
#endif

    if (len > sizeof(samples))
        len = sizeof(samples);
    memcpy(samples, data, len);
    return samples[0];
}

/* C33: the size is compared with the record and then used as the extent
 * of the copy. */
int next_checked(wasm_exec_env_t exec_env, const void *data, uint32_t size)
{
    demo_frame_info_t frame;

    if (size != sizeof(frame))
        return -1;
#ifdef DEMO_CONTROL
    memcpy(&frame, data, sizeof(frame));
#else
    memcpy(&frame, data, size);
#endif
    return (int)frame.bytes;
}

/* C33: the same for a result that is copied out. */
int next_fill(wasm_exec_env_t exec_env, void *out, uint32_t size)
{
    demo_stats_t stats = { 1, 0 };

    if (!out || size != sizeof(stats))
        return -1;
#ifdef DEMO_CONTROL
    memcpy(out, &stats, sizeof(stats));
#else
    memcpy(out, &stats, size);
#endif
    return 0;
}

/* C33: 32-bit words are copied into an array of 32-bit words. */
int next_words(wasm_exec_env_t exec_env, const void *buf)
{
    uint32_t words[4];
#ifdef DEMO_CONTROL
    const uint32_t *in = buf;

    for (uint32_t i = 0; i < 4; i++)
        words[i] = in[i];
#else

    memcpy(words, buf, sizeof(words));
#endif
    return (int)words[0];
}

/* C34: a typed parameter is copied whole into the service's own record,
 * which has the same fields and is declared packed. */
int next_same(wasm_exec_env_t exec_env, const demo_frame_info_t *info)
{
    svc_frame_t frame;

#ifdef DEMO_CONTROL
    frame.frame = info->frame;
    frame.bytes = info->bytes;
#else
    memcpy(&frame, info, sizeof(frame));
#endif
    return (int)frame.bytes;
}

/* A control function of the service with a visible body. It reads its
 * argument as the address of the service's older frame record. */
static int svc_control(int op, ...)
{
    va_list args;
    const svc_frame_v1_t *frame;

    va_start(args, op);
#ifdef DEMO_CONTROL
    frame = va_arg(args, const svc_frame_v1_t *);
#else
    frame = (const svc_frame_v1_t *)va_arg(args, uintptr_t);
#endif
    va_end(args);
    return op + frame->flags;
}

/* V29: the address of a typed parameter is passed on as an integer. */
int next_ctl(wasm_exec_env_t exec_env, const demo_frame_info_t *info)
{
#ifdef DEMO_CONTROL
    return svc_control(1, info);
#else
    return svc_control(1, (uintptr_t)info);
#endif
}

#ifdef DEMO_CONTROL
typedef const void *svc_address_t;
#else
typedef uintptr_t svc_address_t;
#endif

/* The same service function with a fixed parameter. */
static int svc_read(int op, svc_address_t address)
{
    const svc_frame_v1_t *frame = (const svc_frame_v1_t *)address;

    return op + frame->flags;
}

/* V29: the same address through an integer parameter. */
int next_post(wasm_exec_env_t exec_env, const demo_frame_info_t *info)
{
    return svc_read(2, (svc_address_t)info);
}

static NativeSymbol next_natives[] = {
    { "demo_app_next_hist", next_hist, "(*~)i", NULL },
    { "demo_app_next_samples", next_samples, "(*~)i", NULL },
    { "demo_app_next_checked", next_checked, "(*~)i", NULL },
    { "demo_app_next_fill", next_fill, "(*~)i", NULL },
    { "demo_app_next_words", next_words, "(*)i", NULL },
    { "demo_app_next_same", next_same, "(*)i", NULL },
    { "demo_app_next_ctl", next_ctl, "(*)i", NULL },
    { "demo_app_next_post", next_post, "(*)i", NULL },
};

uint32_t get_next_natives(NativeSymbol **natives)
{
    *natives = next_natives;
    return sizeof(next_natives) / sizeof(next_natives[0]);
}
