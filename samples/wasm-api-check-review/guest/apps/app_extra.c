/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Guest application that calls every function of the "extra" module. */
#include "extra_api.h"

int app_main(void)
{
    static uint8_t bytes[16];
    demo_packet_t packet = { { 1, 16 }, { 0 } };
    demo_table_t table = { 4, { 1, 2, 3, 4 } };
    demo_stats_t stats;
    demo_frame_info_t frame = { 1, 64 };
    demo_job_t job = { 1, 0, 16, 16, 16 };
    uint32_t word = 7;
    int result = 0;

    result |= demo_app_extra_head(bytes, sizeof(bytes));
    result |= demo_app_extra_prefix(&packet);
    result |= demo_app_extra_levels(&table);
    result |= demo_app_extra_scan(&stats);
    result |= demo_app_extra_trace(&frame);
    result |= demo_app_extra_note(&frame);
    result |= demo_app_extra_both(&frame);
    result |= demo_app_extra_keep(&frame);
    result |= demo_app_extra_twice(&job);
    result |= demo_app_extra_word(&word);
    result |= demo_app_extra_slot(&frame);
    return result;
}
