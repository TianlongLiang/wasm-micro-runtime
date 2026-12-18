/* Declares the same import again under another C name. */
#include <stdint.h>

__attribute__((__import_module__("sensor"), __import_name__("demo_app_sensor_read")))
int32_t read_sensor_rect(int32_t rect);

int dup_other(void)
{
    static uint16_t rect[4];

    return (int)read_sensor_rect((int32_t)(uintptr_t)rect);
}
