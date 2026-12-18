/* Native "sensor" module. */
#include "demo_native.h"
#include "demo_types.h"

int sensor_read(wasm_exec_env_t exec_env, demo_rect_t *rect)
{
    rect->w = 640;
    rect->h = 480;
    return 0;
}

int sensor_set_gain(wasm_exec_env_t exec_env, uint16_t gain)
{
    return gain > 1000 ? -1 : 0;
}

int sensor_configure(wasm_exec_env_t exec_env, demo_sensor_cfg_t *cfg)
{
    return cfg->mode;
}

static NativeSymbol sensor_natives[] = {
    { "demo_app_sensor_read", sensor_read, "(*)i", NULL },
    { "demo_app_sensor_set_gain", sensor_set_gain, "(i)i", NULL },
    { "demo_app_sensor_configure", sensor_configure, "(*)i", NULL },
};

uint32_t get_sensor_natives(NativeSymbol **natives)
{
    *natives = sensor_natives;
    return sizeof(sensor_natives) / sizeof(sensor_natives[0]);
}
