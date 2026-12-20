/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Guest application that calls every function of the "next" module. */
#include "next_api.h"

int app_main(void)
{
    static uint8_t bytes[16];
    demo_hist_t hist = { { 0 } };
    demo_frame_info_t frame = { 1, 64 };
    demo_stats_t stats;
    uint32_t words[4] = { 1, 2, 3, 4 };
    int result = 0;

    result |= demo_app_next_hist(&hist, sizeof(hist));
    result |= demo_app_next_samples(bytes, sizeof(bytes));
    result |= demo_app_next_checked(&frame);
    result |= demo_app_next_fill(&stats);
    result |= demo_app_next_words(words);
    result |= demo_app_next_same(&frame);
    result |= demo_app_next_ctl(&frame);
    result |= demo_app_next_post(&frame);
    return result;
}
