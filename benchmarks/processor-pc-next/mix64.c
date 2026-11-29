#include <stdint.h>

uint32_t workload(uint32_t seed)
{
    uint64_t table[2048];
    uint64_t state = ((uint64_t)seed << 32) | UINT64_C(0xb97f4a7c);
    for (unsigned i = 0; i < 2048; ++i) {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        table[i] = state;
    }

    uint64_t sum = 0;
    uint64_t mix = 0;
    for (unsigned i = 0; i < 4096; ++i) {
        unsigned first = (i * 6151u + 1709u) & 2047u;
        unsigned second = (i * 5147u + 1201u) & 2047u;
        uint64_t a = table[first];
        uint64_t b = table[second];
        sum += a * UINT64_C(0x9e3779b97f4a7c15);
        mix ^= (b << (i & 63)) | (b >> ((64 - i) & 63));
    }
    uint64_t result = sum ^ mix;
    return (uint32_t)(result ^ (result >> 32));
}
