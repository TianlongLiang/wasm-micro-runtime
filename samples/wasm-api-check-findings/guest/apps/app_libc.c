/* Calls a C library function that the runtime provides. */
#include <stdlib.h>

#include "demo_api.h"

__attribute__((export_name("app_main"))) int app_main(void)
{
    demo_rect_t *rect = calloc(1, sizeof(*rect));

    return rect ? demo_app_vision_get_rect(rect) : -1;
}
