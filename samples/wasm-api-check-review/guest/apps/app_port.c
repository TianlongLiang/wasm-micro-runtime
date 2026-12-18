/* Guest application that calls every function of the "port" module. */
#include "port_api.h"

int app_main(void)
{
    demo_port_cfg_t cfg = { 1, DEMO_PORT_FAST };
    demo_port_name_t name;
    demo_frame_info_t info = { 0, 0 };
    demo_op_t ops[2] = { { 0x10, 1 }, { 0x11, 2 } };
    int16_t points[4] = { 1, 2, 3, 4 }, mapped[4];
    uint32_t rate = 30, gain = 4;
    demo_bus_cfg_t bus;
    int result = 0;

    result |= demo_app_port_configure(&cfg);
    result |= demo_app_port_get_name(&name);
    result |= demo_app_port_open(&info);
    result |= demo_app_port_read_info(&info);
    result |= demo_app_port_apply_ops(ops, 2);
    result |= demo_app_port_map_points(points, mapped, 2);
    result |= demo_app_port_set_rate(&rate, sizeof(rate));
    result |= demo_app_port_read_bus(&bus);
    result |= demo_app_port_set_gain(&gain);
    result |= demo_app_port_submit(&info);
    return result;
}
