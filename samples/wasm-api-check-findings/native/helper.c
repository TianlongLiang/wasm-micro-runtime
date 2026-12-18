/* Buffer check helper in its own file, as in a typical native library. */
#include "demo_native.h"

bool demo_buf_ok(wasm_exec_env_t exec_env, const void *ptr, uint32_t size)
{
    return exec_env && ptr
           && wasm_runtime_validate_native_addr(
               wasm_runtime_get_module_inst(exec_env), (void *)ptr, size);
}
