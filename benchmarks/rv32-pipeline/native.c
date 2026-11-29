#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>

uint32_t workload(uint32_t seed);

static uint64_t now(void)
{
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (uint64_t)time.tv_sec * 1000000000 + time.tv_nsec;
}

int main(void)
{
    const uint32_t seed = 0x12345678;
    const unsigned repeats = 10000;
    const uint32_t expected = workload(seed);

    printf("CHECKSUM %08" PRIx32 "\n", expected);
    for (unsigned sample = 0; sample < 5; ++sample) {
        uint64_t start = now();
        for (unsigned i = 0; i < repeats; ++i) {
            if (workload(seed) != expected)
                return 1;
        }
        printf("NS_PER_RUN %.3f\n", (double)(now() - start) / repeats);
    }
    return 0;
}
