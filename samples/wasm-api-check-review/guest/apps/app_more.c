/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Guest application that calls every function of the "more" module. */
#include "more_api.h"

int app_main(void)
{
    static uint8_t from[8], to[8];
    demo_setup_t setup = { 1, { 100, 2 } };
    demo_frame_info_t frame = { 0, 0 };
    demo_port_cfg_t cfg = { 1, DEMO_PORT_FAST };
    demo_seq_t seq = { 1, { { 0x10, 1 } } };
    int result = 0;

    result |= demo_app_more_copy(to, from, sizeof(to));
    result |= demo_app_more_control(&setup);
    result |= demo_app_more_pull(&frame);
    result |= demo_app_more_swap(&frame);
    result |= demo_app_more_level(&cfg);
    result |= demo_app_more_load(&frame);
    result |= demo_app_more_fill(&frame);
    result |= demo_app_more_sequence(&seq);
    return result;
}
