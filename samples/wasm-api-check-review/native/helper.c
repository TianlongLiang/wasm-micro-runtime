/* Buffer check helper and service stubs, as in a typical native library. */
#include "demo_native.h"
#include "svc_types.h"

bool demo_buf_ok(wasm_exec_env_t exec_env, const void *ptr, uint32_t size)
{
    return exec_env && ptr
           && wasm_runtime_validate_native_addr(
               wasm_runtime_get_module_inst(exec_env), (void *)ptr, size);
}

int svc_configure(const svc_port_cfg_t *cfg)
{
    return cfg->speed == SVC_PORT_FAST;
}

int svc_read_info(demo_frame_info_t *out)
{
    out->frame = 1;
    out->bytes = 64;
    return 0;
}

int svc_apply_ops(const demo_op_t *ops, uint32_t count)
{
    return count ? ops[count - 1].value : 0;
}

int svc_map_points(const int16_t *src, int16_t *dst, uint32_t count)
{
    for (uint32_t i = 0; i < 2 * count; i++)
        dst[i] = (int16_t)(src[i] * 2);
    return 0;
}

/* An older frame layout that the service still uses internally. */
typedef struct {
    uint16_t frame;
    uint16_t flags;
    uint32_t bytes;
} svc_frame_v1_t;

int svc_store(const void *data, uint32_t size)
{
    const svc_frame_v1_t *frame = data;

    return size == sizeof(*frame) ? frame->flags : -1;
}
