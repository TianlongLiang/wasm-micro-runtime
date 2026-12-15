/*
 * Copyright (C) 2019 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include <math.h>
#include <stdio.h>
#include <string.h>
#include "wasm_export.h"
#include "struct_consistent.h"
#include "struct_inconsistent.h"

static int
check_integer(const char *name, unsigned long long expected,
              unsigned long long actual)
{
    printf("  %-20s expected=0x%llX actual=0x%llX %s\n", name, expected, actual,
           expected == actual ? "OK" : "WRONG");
    return expected != actual;
}

static int
check_real(const char *name, double expected, double actual)
{
    int match = fabs(expected - actual) < 0.000001;
    printf("  %-20s expected=%.9g actual=%.9g %s\n", name, expected, actual,
           match ? "OK" : "WRONG");
    return !match;
}

/* WAMR validates *~ before entry. Bound the demonstration's native read too. */
static int
copy_report(void *copy, size_t native_size, const void *input, int guest_size)
{
    size_t count = guest_size > 0 ? (size_t)guest_size : 0;
    int mismatch = count != native_size;
    memset(copy, 0, native_size);
    if (count)
        memcpy(copy, input, count < native_size ? count : native_size);
    printf("  sizeof: WASM=%d native=%zu%s\n", guest_size, native_size,
           mismatch ? " MISMATCH!" : "");
    return mismatch;
}

static int
process_report_native(wasm_exec_env_t exec_env, struct sensor_report *rpt,
                      int size)
{
    struct sensor_report r;
    int errors;
    (void)exec_env;
    printf("\n=== process_report (consistent nested struct) ===\n");
    errors = copy_report(&r, sizeof(r), rpt, size);
    errors += check_integer("sensor_id", 0x42, r.sensor_id);
    errors += check_integer("reading.raw_value", 1024, r.reading.raw_value);
    errors +=
        check_real("reading.calibrated", 23.5, (double)r.reading.calibrated);
    errors += check_integer("timestamp", 0x1234567890ABCDEFULL, r.timestamp);
    errors += check_integer("flags", 0xFF, r.flags);
    errors += check_real("precision", 0.001, r.precision);
    errors += check_integer("status", 1, r.status);
    printf("  Result: %d errors (%s)\n", errors, errors ? "FAIL" : "PASS");
    return errors;
}

static int
configure_device_native(wasm_exec_env_t exec_env, struct device_report *rpt,
                        int size)
{
    struct device_report r;
    int errors;
    (void)exec_env;
    printf("\n=== configure_device (inconsistent nested struct) ===\n");
    errors = copy_report(&r, sizeof(r), rpt, size);
    errors += check_integer("id", 7, r.id);
    errors += check_integer("info.type", 3, r.info.type);
    errors +=
        check_integer("info.serial", 0xDEADBEEFCAFEBABEULL, r.info.serial);
    errors += check_real("voltage", 3.3, (double)r.voltage);
    errors += check_integer("status", DEV_STATUS_ERROR, r.status);
    errors += check_integer("channel", 5, r.channel);
    errors += check_real("calibration", 1.23456789, r.calibration);
    printf("  Result: %d errors (%s)\n", errors, errors ? "FAIL" : "PASS");
    return errors;
}

static void
print_int_native(wasm_exec_env_t exec_env, int value)
{
    (void)exec_env;
    printf("WASM returned: %d\n", value);
}

/* Unused by this guest, illustrating an explicitly untyped buffer API. */
static int
process_raw_native(wasm_exec_env_t exec_env, void *buf, int size)
{
    (void)exec_env;
    (void)buf;
    printf("process_raw: received %d bytes\n", size);
    return 0;
}

static NativeSymbol native_symbols[] = {
    { "process_report", process_report_native, "(*~)i", NULL },
    { "configure_device", configure_device_native, "(*~)i", NULL },
    { "process_raw", process_raw_native, "(*~)i", NULL },
    { "print_int", print_int_native, "(i)", NULL },
};

NativeSymbol *
get_native_symbols(int *count)
{
    *count = sizeof(native_symbols) / sizeof(native_symbols[0]);
    return native_symbols;
}
