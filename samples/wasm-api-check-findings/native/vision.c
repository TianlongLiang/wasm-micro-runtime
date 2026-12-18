/* Native "vision" module. */
#include <string.h>

#include "demo_native.h"
#include "demo_types.h"

/* This private copy of demo_job_t uses the native alignment rules. */
struct native_job {
    uint64_t job_id;
    uint32_t in_handle;
    uint32_t in_size;
    uint32_t out_handle;
    uint32_t out_size;
};

int vision_get_rect(wasm_exec_env_t exec_env, demo_rect_t *out)
{
    out->x = 1;
    out->y = 2;
    out->w = 3;
    out->h = 4;
    return 0;
}

int vision_scale(wasm_exec_env_t exec_env, float *values, float factor)
{
    values[0] *= factor;
    return 0;
}

int vision_submit(wasm_exec_env_t exec_env, uint8_t *job)
{
    const struct native_job *j = (const struct native_job *)job;

    if (!demo_buf_ok(exec_env, job, sizeof(*j)))
        return -1;
    return (int)j->in_size;
}

int vision_clear(wasm_exec_env_t exec_env, void *dst, uint32_t size)
{
    if (!demo_buf_ok(exec_env, dst, size))
        return -1;
    memset(dst, 0, size);
    return 0;
}

static NativeSymbol vision_natives[] = {
    { "demo_app_vision_get_rect", vision_get_rect, "(*)i", NULL },
    { "demo_app_vision_scale", vision_scale, "(*f)i", NULL },
    { "demo_app_vision_submit", vision_submit, "(*)i", NULL },
    { "demo_app_vision_clear", vision_clear, "(*i)i", NULL },
};

uint32_t get_vision_natives(NativeSymbol **natives)
{
    *natives = vision_natives;
    return sizeof(vision_natives) / sizeof(vision_natives[0]);
}
