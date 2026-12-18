/* Records that the guest SDK and the native library both include. */
#ifndef PORT_TYPES_H
#define PORT_TYPES_H

#include <stdint.h>

#pragma pack(push, 1)

typedef enum {
    DEMO_PORT_SLOW = 0,
    DEMO_PORT_FAST = 1,
} demo_port_speed_t;

/* Passed to demo_app_port_configure. The native service keeps its own copy of
 * this record with renamed enumerators (native/svc_types.h). */
typedef struct {
    uint32_t id;
    demo_port_speed_t speed;
} demo_port_cfg_t;

/* Passed to demo_app_port_get_name. Both sides use this definition. */
typedef struct {
    uint32_t id;
    char label[16];
} demo_port_name_t;

/* Passed to demo_app_port_open and demo_app_port_read_info. */
typedef struct {
    uint32_t frame;
    uint32_t bytes;
} demo_frame_info_t;

/* One element of the array passed to demo_app_port_apply_ops. */
typedef struct {
    uint16_t reg;
    uint16_t value;
} demo_op_t;

/* Passed to demo_app_port_read_bus. kind selects the valid union member. */
typedef struct {
    uint32_t kind;
    union {
        struct {
            uint8_t addr;
            uint8_t speed;
        } i2c;
        struct {
            uint32_t hz;
            uint8_t mode;
        } spi;
    };
} demo_bus_cfg_t;

#pragma pack(pop)

#endif
