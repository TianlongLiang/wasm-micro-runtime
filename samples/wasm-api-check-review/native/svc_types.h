/* Types of the native service behind the "port" module. The service predates
 * the guest SDK and keeps its own definitions. */
#ifndef SVC_TYPES_H
#define SVC_TYPES_H

#include <stdint.h>

#include "port_types.h"

#pragma pack(push, 1)

/* Same values as demo_port_speed_t, with the service's own prefix. */
typedef enum {
    SVC_PORT_SLOW = 0,
    SVC_PORT_FAST = 1,
} svc_port_speed_t;

/* Private copy of demo_port_cfg_t. */
typedef struct {
    uint32_t id;
    svc_port_speed_t speed;
} svc_port_cfg_t;

#pragma pack(pop)

int svc_configure(const svc_port_cfg_t *cfg);
int svc_read_info(demo_frame_info_t *out);
int svc_apply_ops(const demo_op_t *ops, uint32_t count);
int svc_map_points(const int16_t *src, int16_t *dst, uint32_t count);
int svc_store(const void *data, uint32_t size);

#endif
