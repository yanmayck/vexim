#include <stdint.h>

uint32_t workload(uint32_t sample)
{
    int32_t samples[32];
    int32_t sum = 0;
    uint32_t report = 0;
    for (uint32_t i = 0; i < 256; ++i) {
        sample ^= sample << 13;
        sample ^= sample >> 17;
        sample ^= sample << 5;
        int32_t reading = (int32_t)(sample >> 22) - 512;
        uint32_t slot = i & 31u;
        sum += reading;
        if (i >= 32u)
            sum -= samples[slot];
        samples[slot] = reading;
        if (sum > 512 || sum < -512)
            report = (report << 1) ^ (uint32_t)sum;
    }
    return report ^ (uint32_t)sum;
}
