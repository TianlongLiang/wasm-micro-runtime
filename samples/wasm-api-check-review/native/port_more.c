/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Native "more" module. Each wrapper shows one item of the follow-up review.
 * Build with -DDEMO_CONTROL for the form that the checker already handles. */
#include <stdint.h>
#include <string.h>

#include "demo_native.h"
#include "more_types.h"
#include "svc_types.h"

/* A bounded copy in the style of a runtime utility library. */
static int demo_copy_bytes(void *dst, uint32_t dst_size, const void *src,
                           uint32_t n)
{
    char *to = (char *)dst;
    char *from = (char *)src;

    if (!to || !from || n > dst_size)
        return -1;
    memcpy(to, from, n);
    return 0;
}

/* C24: bytes are copied through the helper, as in a libc memcpy wrapper. */
int more_copy(wasm_exec_env_t exec_env, void *dst, const void *src,
              uint32_t size)
{
    if (!demo_buf_ok(exec_env, dst, size))
        return -1;
#ifdef DEMO_CONTROL
    memcpy(dst, src, size);
    return 0;
#else
    return demo_copy_bytes(dst, size, src, size);
#endif
}

/* Passes a request and its argument to a device driver, like ioctl. The
 * driver is not part of the database. */
int demo_device_control(int request, ...);

/* V19: the wrapper checks one field. A variadic function then uses the
 * same bytes with a layout of its own. */
int more_control(wasm_exec_env_t exec_env, void *arg, uint32_t size)
{
    const demo_setup_t *setup = arg;

    if (!arg || size != sizeof(*setup) || setup->id > 3)
        return -1;
#ifdef DEMO_CONTROL
    demo_log("setup %p for port %u", arg, setup->id);
    return 0;
#else
    return demo_device_control(1, arg);
#endif
}

/* V20: the typed output is filled from a record with another layout. */
int more_pull(wasm_exec_env_t exec_env, demo_frame_info_t *out)
{
#ifdef DEMO_CONTROL
    demo_frame_info_t frame = { 1, 64 };
#else
    svc_frame_v1_t frame = { 1, 2, 64 };
#endif

    memcpy(out, &frame, sizeof(frame));
    return 0;
}

/* The two fields of demo_frame_info_t in the other order. */
typedef struct {
    uint32_t bytes;
    uint32_t frame;
} svc_swapped_t;

/* V21: the private copy has the guest's field names in another order. */
int more_swap(wasm_exec_env_t exec_env, void *win, uint32_t size)
{
#ifdef DEMO_CONTROL
    const svc_frame_t *in = (const svc_frame_t *)win;
#else
    const svc_swapped_t *in = (const svc_swapped_t *)win;
#endif

    if (!win || size != sizeof(*in))
        return -1;
    return (int)in->bytes;
}

/* Private copy of demo_port_cfg_t that stores the enum as a plain int. */
typedef struct {
    uint32_t id;
    int speed;
} svc_port_level_t;

/* V22: an enum in the shared record, a signed int in the private copy. */
int more_level(wasm_exec_env_t exec_env, void *cfg, uint32_t size)
{
#ifdef DEMO_CONTROL
    const svc_port_mode_t *in = (const svc_port_mode_t *)cfg;
#else
    const svc_port_level_t *in = (const svc_port_level_t *)cfg;
#endif

    if (!cfg || size != sizeof(*in))
        return -1;
    return in->speed == 1;
}

/* C26: the erased input is copied into a local record before use. */
int more_load(wasm_exec_env_t exec_env, const void *in, uint32_t size)
{
#ifdef DEMO_CONTROL
    const demo_frame_info_t *frame = in;

    if (size != sizeof(*frame) || !demo_buf_ok(exec_env, in, size))
        return -1;
    return (int)frame->bytes;
#else
    demo_frame_info_t frame;

    if (size != sizeof(frame) || !demo_buf_ok(exec_env, in, size))
        return -1;
    memcpy(&frame, in, sizeof(frame));
    return (int)frame.bytes;
#endif
}

/* C26: the erased output is filled from a local record whose layout
 * differs from the guest's. */
int more_fill(wasm_exec_env_t exec_env, void *out, uint32_t size)
{
    svc_frame_v1_t frame = { 1, 2, 64 };

    if (size != sizeof(frame) || !demo_buf_ok(exec_env, out, size))
        return -1;
#ifdef DEMO_CONTROL
    *(svc_frame_v1_t *)out = frame;
#else
    memcpy(out, &frame, sizeof(frame));
#endif
    return 0;
}

/* The service's own sequence record. Its elements are wider than demo_op_t,
 * or have the same layout in the control. */
typedef struct {
#ifdef DEMO_CONTROL
    uint16_t reg;
    uint16_t value;
#else
    uint32_t reg;
    uint32_t value;
#endif
} svc_op_t;

typedef struct {
    uint32_t count;
    svc_op_t ops[4];
} svc_seq_t;

/* V23: the wrapper translates the shared record into the service's record.
 * It copies the member array into an array of the service's element type. */
int more_sequence(wasm_exec_env_t exec_env, void *seq, uint32_t size)
{
    const demo_seq_t *in = seq;
    svc_seq_t out = { 0 };

    if (!seq || size != sizeof(*in) || in->count > 4)
        return -1;
    out.count = in->count;
    memcpy(out.ops, in->ops, in->count * sizeof(out.ops[0]));
    return (int)out.ops[0].value;
}

static NativeSymbol more_natives[] = {
    { "demo_app_more_copy", more_copy, "(**~)i", NULL },
    { "demo_app_more_control", more_control, "(*~)i", NULL },
    { "demo_app_more_pull", more_pull, "(*)i", NULL },
    { "demo_app_more_swap", more_swap, "(*~)i", NULL },
    { "demo_app_more_level", more_level, "(*~)i", NULL },
    { "demo_app_more_load", more_load, "(*~)i", NULL },
    { "demo_app_more_fill", more_fill, "(*~)i", NULL },
    { "demo_app_more_sequence", more_sequence, "(*~)i", NULL },
};

uint32_t get_more_natives(NativeSymbol **natives)
{
    *natives = more_natives;
    return sizeof(more_natives) / sizeof(more_natives[0]);
}
