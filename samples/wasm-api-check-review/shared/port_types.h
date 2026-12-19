/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Records that the guest and the native library both include. */
#ifndef PORT_TYPES_H
#define PORT_TYPES_H

#include <stdint.h>

/* Passed to demo_app_port_get_name. */
typedef struct {
    uint32_t id;
    uint8_t label[16];
} demo_port_name_t;

/* Passed to demo_app_port_enqueue. Packed, so its alignment is 1. */
#pragma pack(push, 1)
typedef struct {
    uint64_t job_id;
    uint32_t input;
    uint32_t input_size;
    uint32_t output;
    uint32_t output_size;
} demo_job_t;
#pragma pack(pop)

/* One element of the array passed to demo_app_port_apply_ops. */
typedef struct {
    uint16_t reg;
    uint16_t value;
} demo_op_t;

/* Passed to demo_app_port_setup. */
typedef struct {
    uint32_t exposure;
    uint32_t gain;
} demo_ae_t;

typedef struct {
    uint32_t id;
    demo_ae_t ae;
} demo_setup_t;

/* Filled in by demo_app_port_get_stats. */
typedef struct {
    uint32_t frames;
    uint32_t dropped;
} demo_stats_t;

/* Passed to demo_app_port_push, read_frame and set_window. */
typedef struct {
    uint32_t frame;
    uint32_t bytes;
} demo_frame_info_t;

/* Passed to demo_app_port_configure and set_mode. */
typedef enum {
    DEMO_PORT_SLOW = 0,
    DEMO_PORT_FAST = 1,
} demo_port_speed_t;

typedef struct {
    uint32_t id;
    demo_port_speed_t speed;
} demo_port_cfg_t;

/* Passed to demo_app_port_report. A build option selects the counter width. */
typedef struct {
    uint32_t id;
#ifdef DEMO_WIDE_COUNTERS
    uint64_t bytes;
#else
    uint32_t bytes;
#endif
} demo_report_t;

/* Two records generated from one template header. */
#define DEMO_ITEM_NAME demo_level_item_t
#define DEMO_ITEM_TYPE uint32_t
#include "port_item.h"

#define DEMO_ITEM_NAME demo_total_item_t
#define DEMO_ITEM_TYPE long
#include "port_item.h"

#endif
