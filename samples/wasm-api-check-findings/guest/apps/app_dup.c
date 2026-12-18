/* Declares the raw import itself, without the SDK header. */
#include <stdint.h>

__attribute__((__import_module__("sensor"), __import_name__("demo_app_sensor_read")))
int32_t demo_sensor_read(int32_t rect);

int dup_other(void);

__attribute__((export_name("app_main"))) int app_main(void)
{
    static uint16_t rect[4];

    return (int)demo_sensor_read((int32_t)(uintptr_t)rect) | dup_other();
}
