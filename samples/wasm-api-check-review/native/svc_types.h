/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* A native service with its own copies of some shared records. */
#ifndef SVC_TYPES_H
#define SVC_TYPES_H

#include <stdint.h>

#include "port_types.h"
#include "wasm_export.h"

/* Private copy of demo_job_t. It is not packed, so its alignment is larger. */
typedef struct {
    uint64_t job_id;
    uint32_t input;
    uint32_t input_size;
    uint32_t output;
    uint32_t output_size;
} svc_job_t;

/* The service's own settings record. */
typedef struct {
    uint32_t exposure;
    uint32_t gain;
} svc_ae_t;

typedef struct {
    svc_ae_t ae;
    uint32_t id;
} svc_setup_t;

/* An older frame layout that the service still reads. */
typedef struct {
    uint16_t frame;
    uint16_t flags;
    uint32_t bytes;
} svc_frame_v1_t;

/* Byte-identical private copy of demo_frame_info_t, declared packed. */
#pragma pack(push, 1)
typedef struct {
    uint32_t frame;
    uint32_t bytes;
} svc_frame_t;
#pragma pack(pop)

/* Private copy of demo_port_cfg_t. Its enum has an extra count sentinel. */
typedef enum {
    SVC_PORT_SLOW = 0,
    SVC_PORT_FAST = 1,
    SVC_PORT_SPEED_COUNT,
} svc_port_speed_t;

typedef struct {
    uint32_t id;
    svc_port_speed_t speed;
} svc_port_cfg_t;

/* Private copy of demo_port_cfg_t. It stores the enum as a 32-bit integer. */
typedef struct {
    uint32_t id;
    uint32_t speed;
} svc_port_mode_t;

/* Private copy of demo_frame_info_t with the service's own field names. */
typedef struct {
    uint32_t first;
    uint32_t length;
} svc_window_t;

/* Native view of the guest's demo_msg_t. The pointer is a 32-bit offset. */
typedef struct {
    uint32_t len;
    uint32_t data;
} svc_msg_t;

int svc_enqueue(const svc_job_t *job);
int svc_apply_ops(const demo_op_t *ops, uint32_t count);
int svc_setup(const svc_setup_t *setup);
int svc_send(wasm_module_inst_t inst, const svc_msg_t *msg);
/* Defined in svc_wide.c, which is built with DEMO_WIDE_COUNTERS. */
int svc_report(const demo_report_t *report);

#endif
