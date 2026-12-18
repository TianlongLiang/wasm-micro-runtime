/* Declarations shared by the native demo library. */
#ifndef DEMO_NATIVE_H
#define DEMO_NATIVE_H

#include <stdbool.h>
#include <stdint.h>

#include "wasm_export.h"

/* Wrappers use this helper to validate a guest buffer. */
bool demo_buf_ok(wasm_exec_env_t exec_env, const void *ptr, uint32_t size);

uint32_t get_vision_natives(NativeSymbol **natives);
uint32_t get_sensor_natives(NativeSymbol **natives);
uint32_t get_log_natives(NativeSymbol **natives);

bool demo_register_natives(void);

#endif
