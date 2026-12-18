/* Calls every import that the main scenario checks. */
#include "demo_api.h"

__attribute__((export_name("app_main"))) int app_main(void)
{
    demo_rect_t rect;
    float values[4] = { 1, 2, 3, 4 };
    demo_job_t job = { 1, 2, 16, 3, 16 };
    char buffer[16];
    int status = 0;

    status |= demo_app_vision_get_rect(&rect);
    status |= demo_app_vision_scale(values, 0.5f);
    status |= demo_app_sensor_read(&rect);
    status |= demo_app_sensor_set_gain(100);
    status |= demo_app_vision_submit(&job);
    status |= demo_app_vision_clear(buffer, sizeof(buffer));
    demo_log(1, "status %d\n", status);
    return status;
}
