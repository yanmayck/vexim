#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>

void fill_samples(int32_t samples[256], uint32_t seed);
uint32_t process_frame(const int32_t samples[256]);

static uint64_t now(void)
{
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (uint64_t)time.tv_sec * 1000000000 + time.tv_nsec;
}

int main(void)
{
    int32_t samples[256];
    const unsigned repeats = 10000;
    fill_samples(samples, 0x12345678u);
    const uint32_t expected = process_frame(samples);
    printf("CHECKSUM %08" PRIx32 "\n", expected);
    for (unsigned sample = 0; sample < 5; ++sample) {
        uint64_t start = now();
        for (unsigned i = 0; i < repeats; ++i)
            if (process_frame(samples) != expected) return 1;
        printf("NS_PER_RUN %.3f\n", (double)(now() - start) / repeats);
    }
    return 0;
}
