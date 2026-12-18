/*
 * Guest SDK with the two-layer pattern: a raw import that uses only int32_t,
 * int64_t, float and double, and a typed static inline wrapper that converts
 * every argument with an explicit cast. Applications call the wrappers.
 */
#ifndef DEMO_API_H
#define DEMO_API_H

#include <stdint.h>

#include "demo_types.h"

#define DEMO_IMPORT(module, name) \
    __attribute__((__import_module__(module), __import_name__(name)))

/* Forward the pointer as a wasm32 address. */
/* native sig: "(*)i" */
DEMO_IMPORT("vision", "demo_app_vision_get_rect")
int32_t demo_vision_get_rect(int32_t out);

static inline int demo_app_vision_get_rect(demo_rect_t *out)
{
    return (int)demo_vision_get_rect((int32_t)(uintptr_t)out);
}

/* Forward a floating-point factor alongside the converted pointer. */
/* native sig: "(*f)i" */
DEMO_IMPORT("vision", "demo_app_vision_scale")
int32_t demo_vision_scale(int32_t values, float factor);

static inline int demo_app_vision_scale(float *values, float factor)
{
    return (int)demo_vision_scale((int32_t)(uintptr_t)values, factor);
}

/* Forward the return value through an unchanged local. */
/* native sig: "(*)i" */
DEMO_IMPORT("sensor", "demo_app_sensor_read")
int32_t demo_sensor_read(int32_t rect);

static inline int demo_app_sensor_read(demo_rect_t *rect)
{
    int32_t ret = demo_sensor_read((int32_t)(uintptr_t)rect);
    return (int)ret;
}

/* Both declarations use a narrow gain parameter. */
/* native sig: "(i)i" */
DEMO_IMPORT("sensor", "demo_app_sensor_set_gain")
int32_t demo_sensor_set_gain(int32_t gain);

static inline int demo_app_sensor_set_gain(uint16_t gain)
{
    return (int)demo_sensor_set_gain((int32_t)gain);
}

/* Pass a configuration record with bitfields. */
/* native sig: "(*)i" */
DEMO_IMPORT("sensor", "demo_app_sensor_configure")
int32_t demo_sensor_configure(int32_t cfg);

static inline int demo_app_sensor_configure(const demo_sensor_cfg_t *cfg)
{
    return (int)demo_sensor_configure((int32_t)(uintptr_t)cfg);
}

/* The host casts this pointer to a separate native record. */
/* native sig: "(*)i" */
DEMO_IMPORT("vision", "demo_app_vision_submit")
int32_t demo_vision_submit(int32_t job);

static inline int demo_app_vision_submit(const demo_job_t *job)
{
    return (int)demo_vision_submit((int32_t)(uintptr_t)job);
}

/* Both sides use void pointers. A native helper checks the buffer. */
/* native sig: "(*i)i" */
DEMO_IMPORT("vision", "demo_app_vision_clear")
int32_t demo_vision_clear(int32_t dst, int32_t size);

static inline int demo_app_vision_clear(void *dst, uint32_t size)
{
    return (int)demo_vision_clear((int32_t)(uintptr_t)dst, (int32_t)size);
}

#ifdef DEMO_LOG_DICT
/* Message-ID logging sends a numeric message id instead of the format string. The
 * import changes with this macro, so the guest and the native library must be
 * built with the same setting. */
/* native sig: "(ii)i" */
DEMO_IMPORT("log", "demo_log_dict")
int32_t demo_log_dict(int32_t level, int32_t id);
#define demo_log(level, fmt, ...) demo_log_dict((level), __LINE__)
#else
/* Import a variadic logger directly. */
/* native sig: "(i$*)i" */
DEMO_IMPORT("log", "demo_log")
int demo_log(int level, const char *fmt, ...);
#endif

#endif
