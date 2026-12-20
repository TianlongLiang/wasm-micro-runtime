/* Linked imports exercise real enabled Linux provider tables. */
#include <stdbool.h>
#include <stdint.h>
#include <sys/types.h>
#include <sys/socket.h>
#include <wasi/api.h>
#include "wasi_socket_ext.h"

uint32_t
read_descriptors(__wasi_fd_t fd, const __wasi_iovec_t *iovs, uint32_t count,
                 __wasi_size_t *read)
    __attribute__((import_module("wasi_snapshot_preview1"),
                   import_name("fd_read")));
uint64_t
builtin_clock(void) __attribute__((import_module("env"), import_name("clock")));
int32_t
native_pthread_self(void)
    __attribute__((import_module("env"), import_name("pthread_self")));

__attribute__((export_name("run"))) int
run(void)
{
    uint8_t buffer[8];
    __wasi_iovec_t descriptors[] = { { buffer, sizeof(buffer) } };
    __wasi_size_t read = 0;
    bool reuse = false;
    uint32_t status = read_descriptors(0, descriptors, 1, &read);
    status += __wasi_sock_get_reuse_addr(0, &reuse);
    status += __wasi_sock_set_recv_buf_size(0, 4096);
    status += __wasi_sock_set_send_buf_size(0, 4096);
    return (int)(status + read + native_pthread_self() + builtin_clock());
}

#ifdef TEST_SOCKET_BUFFER_SIZE
__attribute__((export_name("check_buffer_size"))) int
check_buffer_size(void)
{
    __wasi_size_t size = 0;
    return __wasi_sock_get_recv_buf_size(0, &size)
           + __wasi_sock_get_send_buf_size(0, &size);
}
#endif
