/* Records that the guest SDK and the native library both include. */
#ifndef DEMO_TYPES_H
#define DEMO_TYPES_H

#include <stdint.h>

#pragma pack(push, 1)

/* Passed by pointer to demo_app_vision_get_rect and demo_app_sensor_read. */
typedef struct {
    uint16_t x;
    uint16_t y;
    uint16_t w;
    uint16_t h;
} demo_rect_t;

/* Passed by pointer to demo_app_vision_submit. The native library should use
 * this type. It uses a private mirror instead (see native/vision.c). */
typedef struct {
    uint64_t job_id;
    uint32_t in_handle;
    uint32_t in_size;
    uint32_t out_handle;
    uint32_t out_size;
} demo_job_t;

/* A record with bitfields, passed to demo_app_sensor_configure. */
typedef struct {
    uint8_t mode : 4;
    uint8_t flags : 4;
    uint16_t gain;
} demo_sensor_cfg_t;

#pragma pack(pop)

#endif
