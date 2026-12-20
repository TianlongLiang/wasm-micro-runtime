/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Native "extra" module. Each wrapper shows one item of the third review.
 * Build with -DDEMO_CONTROL for the form that the checker already handles. */
#include <stdarg.h>
#include <stdint.h>
#include <string.h>

#include "demo_native.h"
#include "extra_types.h"
#include "svc_types.h"

/* V25: bytes on both sides. The wrapper copies the leading bytes into a
 * local header record, the usual way to read a header from a byte stream. */
int extra_head(wasm_exec_env_t exec_env, const uint8_t *data, uint32_t len)
{
#ifdef DEMO_CONTROL
    if (len < 4)
        return -1;
    return data[0] | (data[1] << 8);
#else
    demo_head_t head;

    if (len < sizeof(head))
        return -1;
    memcpy(&head, data, sizeof(head));
    return head.kind;
#endif
}

/* V25: the guest passes a packet. The wrapper copies only the header, which
 * is the first member of the shared packet record. */
int extra_prefix(wasm_exec_env_t exec_env, const void *packet, uint32_t size)
{
#ifdef DEMO_CONTROL
    demo_packet_t whole;

    if (size != sizeof(whole))
        return -1;
    memcpy(&whole, packet, sizeof(whole));
    return whole.head.length;
#else
    demo_head_t head;

    if (size < sizeof(head))
        return -1;
    memcpy(&head, packet, sizeof(head));
    return head.length;
#endif
}

/* V26: a member array of 16-bit values is copied into wider elements. */
int extra_levels(wasm_exec_env_t exec_env, const demo_table_t *table)
{
#ifdef DEMO_CONTROL
    uint16_t levels[4];
#else
    uint32_t levels[4];
#endif

    memcpy(levels, table->levels, sizeof(levels));
    return (int)levels[0];
}

/* Stores the values that it reads from the text, like vsscanf. Prints a
 * message, like vprintf. Neither function is part of the database. */
int demo_vscan(const char *text, const char *format, va_list args)
    __attribute__((format(scanf, 2, 0)));
void demo_vprint(const char *format, va_list args)
    __attribute__((format(printf, 1, 0)));

#ifdef DEMO_CONTROL
/* The body only forwards its argument list to a printing function. */
static void demo_print_all(const char *format, ...)
{
    va_list args;

    va_start(args, format);
    demo_vprint(format, args);
    va_end(args);
}
#else
/* The body only forwards its argument list to a scanning function. */
static void demo_scan_all(const char *text, const char *format, ...)
{
    va_list args;

    va_start(args, format);
    demo_vscan(text, format, args);
    va_end(args);
}
#endif

/* V27: the erased pointer is cast to the guest's record. The forwarding
 * function then stores a 16-bit value through the same pointer. */
int extra_scan(wasm_exec_env_t exec_env, void *out, uint32_t size)
{
    demo_stats_t *stats = out;

    if (!out || size != sizeof(*stats))
        return -1;
    stats->frames = 0;
#ifdef DEMO_CONTROL
    demo_print_all("stats at %p", out);
#else
    demo_scan_all("7", "%hu", out);
#endif
    return 0;
}

/* C28: the address of a typed parameter is printed as an integer, a common
 * form where the logging function has no pointer conversion. */
int extra_trace(wasm_exec_env_t exec_env, const demo_frame_info_t *info)
{
#ifdef DEMO_CONTROL
    demo_log("frame info at %p", (void *)info);
#else
    demo_log("frame info at 0x%x", (unsigned int)(uintptr_t)info);
#endif
    return (int)info->bytes;
}

/* C28: the same for an erased parameter, on the failure path. */
int extra_note(wasm_exec_env_t exec_env, void *buf, uint32_t size)
{
    const demo_frame_info_t *in = buf;

    if (!buf || size != sizeof(*in)) {
#ifdef DEMO_CONTROL
        demo_log("bad frame buffer %p of %u bytes", buf, size);
#else
        demo_log("bad frame buffer 0x%x of %u bytes",
                 (unsigned int)(uintptr_t)buf, size);
#endif
        return -1;
    }
    return (int)in->bytes;
}

static demo_frame_info_t last_frame;

/* C29: one field is checked through a typed pointer. The same record is
 * then copied from the erased pointer. Both uses name the guest's type. */
int extra_both(wasm_exec_env_t exec_env, const void *buf, uint32_t size)
{
    const demo_frame_info_t *in = buf;

    if (!buf || size != sizeof(*in) || in->bytes == 0)
        return -1;
#ifdef DEMO_CONTROL
    last_frame = *in;
#else
    memcpy(&last_frame, buf, sizeof(last_frame));
#endif
    return 0;
}

/* C29: the same, copying from the typed pointer. */
int extra_keep(wasm_exec_env_t exec_env, const void *buf, uint32_t size)
{
    const demo_frame_info_t *in = buf;

    if (!buf || size != sizeof(*in) || in->bytes == 0)
        return -1;
#ifdef DEMO_CONTROL
    last_frame = *in;
#else
    memcpy(&last_frame, in, sizeof(last_frame));
#endif
    return 0;
}

/* C29: the packed guest record is read in place through the service's
 * unpacked copy. With the additional copy the alignment difference is no
 * longer reported. */
int extra_twice(wasm_exec_env_t exec_env, uint8_t *job_bytes, uint32_t size)
{
    const svc_job_t *job = (const svc_job_t *)job_bytes;
#ifndef DEMO_CONTROL
    svc_job_t saved;
#endif

    if (!job_bytes || size != sizeof(*job))
        return -1;
#ifndef DEMO_CONTROL
    memcpy(&saved, job_bytes, sizeof(saved));
    if (saved.input_size == 0)
        return -1;
#endif
    return svc_enqueue(job);
}

/* C30: one 32-bit value is read with memcpy, which needs no alignment. */
int extra_word(wasm_exec_env_t exec_env, const void *value)
{
#ifdef DEMO_CONTROL
    const uint32_t *word = value;

    return (int)*word;
#else
    uint32_t word;

    memcpy(&word, value, sizeof(word));
    return (int)word;
#endif
}

static svc_frame_v1_t slots[2];

#ifndef DEMO_CONTROL
static svc_frame_v1_t *svc_slot(uint32_t index)
{
    return &slots[index & 1];
}
#endif

/* C31: the input is copied into a record that is reached through a
 * pointer. That record has another layout than the guest's. */
int extra_slot(wasm_exec_env_t exec_env, const void *buf, uint32_t size)
{
#ifdef DEMO_CONTROL
    if (size != sizeof(slots[0]))
        return -1;
    memcpy(&slots[0], buf, sizeof(slots[0]));
    return slots[0].flags;
#else
    svc_frame_v1_t *slot = svc_slot(0);

    if (size != sizeof(*slot))
        return -1;
    memcpy(slot, buf, sizeof(*slot));
    return slot->flags;
#endif
}

static NativeSymbol extra_natives[] = {
    { "demo_app_extra_head", extra_head, "(*~)i", NULL },
    { "demo_app_extra_prefix", extra_prefix, "(*~)i", NULL },
    { "demo_app_extra_levels", extra_levels, "(*)i", NULL },
    { "demo_app_extra_scan", extra_scan, "(*~)i", NULL },
    { "demo_app_extra_trace", extra_trace, "(*)i", NULL },
    { "demo_app_extra_note", extra_note, "(*~)i", NULL },
    { "demo_app_extra_both", extra_both, "(*~)i", NULL },
    { "demo_app_extra_keep", extra_keep, "(*~)i", NULL },
    { "demo_app_extra_twice", extra_twice, "(*~)i", NULL },
    { "demo_app_extra_word", extra_word, "(*)i", NULL },
    { "demo_app_extra_slot", extra_slot, "(*~)i", NULL },
};

uint32_t get_extra_natives(NativeSymbol **natives)
{
    *natives = extra_natives;
    return sizeof(extra_natives) / sizeof(extra_natives[0]);
}
