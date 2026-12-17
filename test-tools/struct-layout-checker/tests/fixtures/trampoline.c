#include <stdint.h>
#include <stdbool.h>

static int
inspect(void *env, int8_t a, uint16_t b, bool c, int16_t d, uint8_t e, int8_t f,
        uint16_t g, bool h)
{
    return env == 0 && a == -7 && b == 65535 && c && d == -300 && e == 255
           && f == -1 && g == 4097 && !h;
}

extern int
invokeNative(void *function, uint64_t *argv, uint64_t stacks);

int
main(void)
{
    /* The first eight slots are reserved for floating-point arguments. */
    uint64_t argv[] = { [8] = 0, (uint32_t)-7, 65535, 1, (uint32_t)-300,
                        255,     (uint32_t)-1, 4097,  0 };
    return !invokeNative((void *)inspect, argv, 3);
}
