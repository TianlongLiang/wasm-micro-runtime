/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Guest application that calls every function of the "port" module. */
#include "port_api.h"

int app_main(void)
{
    static uint8_t text[8];
    demo_port_name_t name;
    demo_job_t job = { 1, 0, 16, 16, 16 };
    demo_op_t ops[2] = { { 0x10, 1 }, { 0x11, 2 } };
    demo_setup_t setup = { 1, { 100, 2 } };
    demo_stats_t stats;
    demo_frame_info_t frame = { 0, 0 };
    demo_report_t report = { 1, 64 };
    demo_port_cfg_t cfg = { 1, DEMO_PORT_FAST };
    demo_msg_t msg = { sizeof(text), text };
    demo_level_item_t level = { { 1, 2 }, 1 };
    demo_total_item_t total = { { 1, 2 }, 1 };
    uint64_t now;
    int result = 0;

    result |= demo_app_port_get_name(&name);
    result |= demo_app_port_enqueue(&job);
    result |= demo_app_port_apply_ops(ops, 2);
    result |= demo_app_port_setup(&setup);
    result |= demo_app_port_get_stats(&stats);
    result |= demo_app_port_read_stats(&stats);
    result |= demo_app_port_push(&frame);
    result |= demo_app_port_report(&report);
    result |= demo_app_port_read_frame(&frame);
    result |= demo_app_port_get_time(&now);
    result |= demo_app_port_configure(&cfg);
    result |= demo_app_port_set_mode(&cfg);
    result |= demo_app_port_set_window(&frame);
    result |= demo_app_port_send(&msg);
    result |= demo_app_port_read_level(&level);
    result |= demo_app_port_read_total(&total);
    return result;
}
