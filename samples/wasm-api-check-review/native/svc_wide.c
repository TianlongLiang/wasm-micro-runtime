/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* V13: this part of the service is built with wide counters. The define
 * stands for a compiler option that only this library uses. */
#define DEMO_WIDE_COUNTERS 1
#include "svc_types.h"

int svc_report(const demo_report_t *report)
{
    return (int)report->bytes;
}
