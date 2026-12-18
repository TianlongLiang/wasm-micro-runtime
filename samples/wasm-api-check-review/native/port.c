/* Native "port" module. Each wrapper shows one item from the README. */
#include <stdint.h>
#include <string.h>

#include "demo_native.h"
#include "svc_types.h"

/* Build with -DDEMO_EXPLICIT_CASTS for the control case of C2 and C3, where
 * every conversion of an erased pointer is written as a cast. */
#ifdef DEMO_EXPLICIT_CASTS
#define TO(type, ptr) ((type)(ptr))
#else
#define TO(type, ptr) (ptr)
#endif

/* V5: an explicit cast to the service's private copy, whose enumerators have a
 * different prefix but the same values. */
int port_configure(wasm_exec_env_t exec_env, void *cfg, uint32_t size)
{
    if (!cfg || size != sizeof(svc_port_cfg_t))
        return -1;
    return svc_configure((const svc_port_cfg_t *)cfg);
}

/* P1: the shared record contains plain char. */
int port_get_name(wasm_exec_env_t exec_env, demo_port_name_t *out)
{
    out->id = 7;
    strncpy(out->label, "port0", sizeof(out->label));
    return 0;
}

/* C2: implicit conversion when a typed local is initialized. */
int port_open(wasm_exec_env_t exec_env, void *cfg, uint32_t size)
{
    const demo_frame_info_t *info = TO(const demo_frame_info_t *, cfg);

    if (!cfg || size != sizeof(*info))
        return -1;
    return (int)info->frame;
}

/* C2: implicit conversion when the pointer is passed to a typed parameter. */
int port_read_info(wasm_exec_env_t exec_env, void *out, uint32_t size)
{
    if (!out || size != sizeof(demo_frame_info_t))
        return -1;
    return svc_read_info(TO(demo_frame_info_t *, out));
}

/* C2: an array of count records, validated by a helper, then passed on. */
int port_apply_ops(wasm_exec_env_t exec_env, void *ops, uint32_t count)
{
    if (count == 0 || count > 8 || !demo_buf_ok(exec_env, ops, count * sizeof(demo_op_t)))
        return -1;
    return svc_apply_ops(TO(const demo_op_t *, ops), count);
}

/* C3: arrays of a scalar type, validated by a helper, then passed on. */
int port_map_points(wasm_exec_env_t exec_env, const void *src, void *dst, uint32_t count)
{
    uint32_t bytes = count * 2 * sizeof(int16_t);

    if (count > 64 || !demo_buf_ok(exec_env, src, bytes) || !demo_buf_ok(exec_env, dst, bytes))
        return -1;
    return svc_map_points(TO(const int16_t *, src), TO(int16_t *, dst), count);
}

/* C4: this configuration of the library ignores the parameter. */
int port_set_rate(wasm_exec_env_t exec_env, void *rate, uint32_t size)
{
#ifdef DEMO_PORT_HAS_RATE
    if (!rate || size != sizeof(uint32_t))
        return -1;
    return (int)*(const uint32_t *)rate;
#else
    return 0;
#endif
}

/* C5: the shared record contains an anonymous union. */
int port_read_bus(wasm_exec_env_t exec_env, demo_bus_cfg_t *cfg, uint32_t size)
{
    if (size != sizeof(*cfg))
        return -1;
    cfg->kind = 1;
    cfg->i2c.addr = 0x36;
    cfg->i2c.speed = 1;
    return 0;
}

/* C6: a typed pointer to a scalar. The guest facade passes sizeof(*gain). */
int port_set_gain(wasm_exec_env_t exec_env, const uint32_t *gain, uint32_t size)
{
    if (size != sizeof(*gain))
        return -1;
    return (int)*gain;
}

/* V2: the cast result is passed on as const void *. The service reads the
 * buffer with another layout (native/helper.c). */
int port_submit(wasm_exec_env_t exec_env, void *info, uint32_t size)
{
    if (!info || size != sizeof(demo_frame_info_t))
        return -1;
    return svc_store((const demo_frame_info_t *)info, size);
}

static NativeSymbol port_natives[] = {
    { "demo_app_port_configure", port_configure, "(*~)i", NULL },
    { "demo_app_port_get_name", port_get_name, "(*)i", NULL },
    { "demo_app_port_open", port_open, "(*~)i", NULL },
    { "demo_app_port_read_info", port_read_info, "(*~)i", NULL },
    { "demo_app_port_apply_ops", port_apply_ops, "(*i)i", NULL },
    { "demo_app_port_map_points", port_map_points, "(**i)i", NULL },
    { "demo_app_port_set_rate", port_set_rate, "(*~)i", NULL },
    { "demo_app_port_read_bus", port_read_bus, "(*~)i", NULL },
    { "demo_app_port_set_gain", port_set_gain, "(*~)i", NULL },
    { "demo_app_port_submit", port_submit, "(*~)i", NULL },
};

uint32_t get_port_natives(NativeSymbol **natives)
{
    *natives = port_natives;
    return sizeof(port_natives) / sizeof(port_natives[0]);
}
