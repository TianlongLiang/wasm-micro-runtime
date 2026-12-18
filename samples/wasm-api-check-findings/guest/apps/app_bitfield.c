/* Passes a record with bitfields. */
#include "demo_api.h"

__attribute__((export_name("app_main"))) int app_main(void)
{
    demo_sensor_cfg_t cfg = { 1, 2, 300 };
    demo_rect_t rect;

    return demo_app_sensor_configure(&cfg) | demo_app_vision_get_rect(&rect);
}
