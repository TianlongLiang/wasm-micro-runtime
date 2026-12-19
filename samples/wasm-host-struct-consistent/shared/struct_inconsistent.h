/*
 * Copyright (C) 2019 Intel Corporation.  All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

/* Deliberately broken layout — used to demonstrate the checker. See README. */

#ifndef STRUCT_INCONSISTENT_H
#define STRUCT_INCONSISTENT_H

#include <stdint.h>

enum device_status {
    DEV_STATUS_OFF = 0,
    DEV_STATUS_ON = 1,
    DEV_STATUS_STANDBY = 2,
    DEV_STATUS_ERROR = 3,
};

struct device_info {
    uint8_t type;
    uint64_t serial;
};

struct device_report {
    uint8_t id;
    struct device_info info;
    float voltage;
    enum device_status status;
    uint8_t channel;
    double calibration;
};

#endif /* STRUCT_INCONSISTENT_H */
