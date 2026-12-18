/*
 * Guest SDK for the "port" module. Each function has a raw import that uses
 * only int32_t and a typed static inline wrapper that applications call.
 */
#ifndef PORT_API_H
#define PORT_API_H

#include <stdint.h>

#include "port_types.h"

#define DEMO_IMPORT(name) \
    __attribute__((__import_module__("port"), __import_name__(name)))

/* native sig: "(*~)i" */
DEMO_IMPORT("demo_app_port_configure")
int32_t demo_port_configure(int32_t cfg, int32_t size);

static inline int demo_app_port_configure(const demo_port_cfg_t *cfg)
{
    return (int)demo_port_configure((int32_t)(uintptr_t)cfg, (int32_t)sizeof(*cfg));
}

/* native sig: "(*)i" */
DEMO_IMPORT("demo_app_port_get_name")
int32_t demo_port_get_name(int32_t out);

static inline int demo_app_port_get_name(demo_port_name_t *out)
{
    return (int)demo_port_get_name((int32_t)(uintptr_t)out);
}

/* native sig: "(*~)i" */
DEMO_IMPORT("demo_app_port_open")
int32_t demo_port_open(int32_t info, int32_t size);

static inline int demo_app_port_open(const demo_frame_info_t *info)
{
    return (int)demo_port_open((int32_t)(uintptr_t)info, (int32_t)sizeof(*info));
}

/* native sig: "(*~)i" */
DEMO_IMPORT("demo_app_port_read_info")
int32_t demo_port_read_info(int32_t out, int32_t size);

static inline int demo_app_port_read_info(demo_frame_info_t *out)
{
    return (int)demo_port_read_info((int32_t)(uintptr_t)out, (int32_t)sizeof(*out));
}

/* The count is a number of elements, not bytes, so the signature uses "i". */
/* native sig: "(*i)i" */
DEMO_IMPORT("demo_app_port_apply_ops")
int32_t demo_port_apply_ops(int32_t ops, int32_t count);

static inline int demo_app_port_apply_ops(const demo_op_t *ops, uint32_t count)
{
    return (int)demo_port_apply_ops((int32_t)(uintptr_t)ops, (int32_t)count);
}

/* Arrays of count points with two int16_t coordinates each. */
/* native sig: "(**i)i" */
DEMO_IMPORT("demo_app_port_map_points")
int32_t demo_port_map_points(int32_t src, int32_t dst, int32_t count);

static inline int demo_app_port_map_points(const int16_t *src, int16_t *dst, uint32_t count)
{
    return (int)demo_port_map_points((int32_t)(uintptr_t)src, (int32_t)(uintptr_t)dst,
                                     (int32_t)count);
}

/* native sig: "(*~)i" */
DEMO_IMPORT("demo_app_port_set_rate")
int32_t demo_port_set_rate(int32_t rate, int32_t size);

static inline int demo_app_port_set_rate(uint32_t *rate, uint32_t size)
{
    int32_t ret = demo_port_set_rate((int32_t)(uintptr_t)rate, (int32_t)size);
    return (int)ret;
}

/* native sig: "(*~)i" */
DEMO_IMPORT("demo_app_port_read_bus")
int32_t demo_port_read_bus(int32_t cfg, int32_t size);

static inline int demo_app_port_read_bus(demo_bus_cfg_t *cfg)
{
    return (int)demo_port_read_bus((int32_t)(uintptr_t)cfg, (int32_t)sizeof(*cfg));
}

/* The facade supplies the size of a scalar pointee. */
/* native sig: "(*~)i" */
DEMO_IMPORT("demo_app_port_set_gain")
int32_t demo_port_set_gain(int32_t gain, int32_t size);

static inline int demo_app_port_set_gain(const uint32_t *gain)
{
    return (int)demo_port_set_gain((int32_t)(uintptr_t)gain, (int32_t)sizeof(*gain));
}

/* native sig: "(*~)i" */
DEMO_IMPORT("demo_app_port_submit")
int32_t demo_port_submit(int32_t info, int32_t size);

static inline int demo_app_port_submit(const demo_frame_info_t *info)
{
    return (int)demo_port_submit((int32_t)(uintptr_t)info, (int32_t)sizeof(*info));
}

#endif
