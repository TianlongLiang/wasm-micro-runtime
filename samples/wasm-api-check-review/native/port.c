/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Native "port" module. Each wrapper shows one item from the README.
 * Build with -DDEMO_CONTROL for the form that the checker already handles. */
#include <stdint.h>
#include <string.h>

#include "demo_native.h"
#include "svc_types.h"

/* Used by the registration items. */
int port_get_name(wasm_exec_env_t exec_env, demo_port_name_t *out)
{
    out->id = 7;
    out->label[0] = 0;
    return 0;
}

/* C14: the helper checks the buffer and prints the pointer on failure.
 * The wrapper then uses the service's unpacked copy of the record. */
int port_enqueue(wasm_exec_env_t exec_env, uint8_t *job_bytes)
{
    const svc_job_t *job = (const svc_job_t *)job_bytes;

    if (!demo_buf_ok(exec_env, job_bytes, sizeof(*job)))
        return -1;
    if (job->input_size == 0 || job->output_size == 0)
        return -1;
    return svc_enqueue(job);
}

/* C14: an array of count records, checked by the same helper. */
int port_apply_ops(wasm_exec_env_t exec_env, void *ops, uint32_t count)
{
    if (count == 0 || count > 8
        || !demo_buf_ok(exec_env, ops, count * sizeof(demo_op_t)))
        return -1;
    return svc_apply_ops(ops, count);
}

/* C15: the fields are copied into the service's record in a braced
 * initializer. */
int port_setup(wasm_exec_env_t exec_env, void *cfg, uint32_t size)
{
    const demo_setup_t *in = cfg;
    svc_setup_t out = { 0 };

    if (!cfg || size != sizeof(*in))
        return -1;
#ifdef DEMO_CONTROL
    out.ae.exposure = in->ae.exposure;
    out.ae.gain = in->ae.gain;
#else
    out.ae = (svc_ae_t){ .exposure = in->ae.exposure, .gain = in->ae.gain };
#endif
    out.id = in->id;
    return svc_setup(&out);
}

/* C16: the typed pointer is assigned after the checks, not initialized. */
int port_get_stats(wasm_exec_env_t exec_env, void *buf, uint32_t size)
{
#ifdef DEMO_CONTROL
    demo_stats_t *out = buf;

    if (!buf || size != sizeof(*out))
        return -1;
#else
    demo_stats_t *out;

    if (!buf || size != sizeof(*out))
        return -1;
    out = buf;
#endif
    out->frames = 1;
    out->dropped = 0;
    return 0;
}

/* C16: the output record is cleared through the typed pointer. */
int port_read_stats(wasm_exec_env_t exec_env, void *buf, uint32_t size)
{
    demo_stats_t *out = buf;

    if (!buf || size != sizeof(*out))
        return -1;
#ifndef DEMO_CONTROL
    memset(out, 0, sizeof(*out));
#endif
    out->frames = 1;
    return 0;
}

/* V12: a typed parameter is copied into a record with another layout. */
int port_push(wasm_exec_env_t exec_env, const demo_frame_info_t *info)
{
    svc_frame_v1_t frame;

    memcpy(&frame, info, sizeof(frame));
    return frame.flags;
}

/* V13: svc_report is compiled with another definition of demo_report_t. */
int port_report(wasm_exec_env_t exec_env, void *report, uint32_t size)
{
    if (!report || size != sizeof(demo_report_t))
        return -1;
    return svc_report((const demo_report_t *)report);
}

/* V16: the private copy is packed. Its size and offsets are the same. */
int port_read_frame(wasm_exec_env_t exec_env, void *out, uint32_t size)
{
    svc_frame_t *frame = (svc_frame_t *)out;

    if (!out || size != sizeof(*frame))
        return -1;
    frame->frame = 1;
    frame->bytes = 64;
    return 0;
}

/* V16: a 64-bit pointee. Some 32-bit native targets align it to 4. */
int port_get_time(wasm_exec_env_t exec_env, uint64_t *out)
{
    *out = 1;
    return 0;
}

/* V17: the private copy's enum has a count sentinel. */
int port_configure(wasm_exec_env_t exec_env, void *cfg, uint32_t size)
{
    const svc_port_cfg_t *in = (const svc_port_cfg_t *)cfg;

    if (!cfg || size != sizeof(*in))
        return -1;
    return in->speed == SVC_PORT_FAST;
}

/* V17: the private copy stores the enum as a 32-bit integer. */
int port_set_mode(wasm_exec_env_t exec_env, void *cfg, uint32_t size)
{
    const svc_port_mode_t *in = (const svc_port_mode_t *)cfg;

    if (!cfg || size != sizeof(*in))
        return -1;
    return in->speed == 1;
}

/* V17: the private copy uses the service's own field names. */
int port_set_window(wasm_exec_env_t exec_env, void *win, uint32_t size)
{
    const svc_window_t *in = (const svc_window_t *)win;

    if (!win || size != sizeof(*in))
        return -1;
    return (int)in->length;
}

/* V18: the embedded offset is translated by svc_send, not here. */
int port_send(wasm_exec_env_t exec_env, const svc_msg_t *msg)
{
    wasm_module_inst_t inst = wasm_runtime_get_module_inst(exec_env);
#ifdef DEMO_CONTROL
    const uint8_t *data = wasm_runtime_addr_app_to_native(inst, msg->data);

    return data && msg->len ? data[0] : -1;
#else
    return svc_send(inst, msg);
#endif
}

/* V14: both records come from port_item.h. */
int port_read_level(wasm_exec_env_t exec_env, const demo_level_item_t *item)
{
    return (int)item->item.value;
}

int port_read_total(wasm_exec_env_t exec_env, const demo_total_item_t *item)
{
    return (int)item->item.value;
}

static NativeSymbol port_natives[] = {
    { "demo_app_port_get_name", port_get_name, "(*)i", NULL },
    { "demo_app_port_enqueue", port_enqueue, "(*)i", NULL },
    { "demo_app_port_apply_ops", port_apply_ops, "(*i)i", NULL },
    { "demo_app_port_setup", port_setup, "(*~)i", NULL },
    { "demo_app_port_get_stats", port_get_stats, "(*~)i", NULL },
    { "demo_app_port_read_stats", port_read_stats, "(*~)i", NULL },
    { "demo_app_port_push", port_push, "(*)i", NULL },
    { "demo_app_port_report", port_report, "(*~)i", NULL },
    { "demo_app_port_read_frame", port_read_frame, "(*~)i", NULL },
    { "demo_app_port_get_time", port_get_time, "(*)i", NULL },
    { "demo_app_port_configure", port_configure, "(*~)i", NULL },
    { "demo_app_port_set_mode", port_set_mode, "(*~)i", NULL },
    { "demo_app_port_set_window", port_set_window, "(*~)i", NULL },
    { "demo_app_port_send", port_send, "(*)i", NULL },
    { "demo_app_port_read_level", port_read_level, "(*)i", NULL },
    { "demo_app_port_read_total", port_read_total, "(*)i", NULL },
};

uint32_t get_port_natives(NativeSymbol **natives)
{
    *natives = port_natives;
    return sizeof(port_natives) / sizeof(port_natives[0]);
}
