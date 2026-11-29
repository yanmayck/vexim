#define _POSIX_C_SOURCE 200809L

#include <immintrin.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { CHANNELS = 8, FEATURES = 64, GROUPS = FEATURES / 4 };

struct prepared {
    int32_t correction[CHANNELS];
    uint32_t activations[GROUPS];
    int8_t weights[GROUPS][CHANNELS][4];
    unsigned groups;
    unsigned elements;
};

static struct prepared prepare(const int8_t a[FEATURES],
                               const int8_t w[FEATURES][CHANNELS], int compact)
{
    struct prepared packed = {0};
    for (unsigned k = 0; k < FEATURES; ++k) {
        int nonzero = 0;
        for (unsigned n = 0; n < CHANNELS; ++n)
            nonzero |= w[k][n] != 0;
        if (compact && !nonzero)
            continue;
        const unsigned group = packed.elements / 4;
        const unsigned lane = packed.elements % 4;
        const uint8_t biased = (uint8_t)((int)a[k] + 128);
        packed.activations[group] |= (uint32_t)biased << (lane * 8);
        for (unsigned n = 0; n < CHANNELS; ++n) {
            packed.weights[group][n][lane] = w[k][n];
            packed.correction[n] -= (int32_t)w[k][n] * 128;
        }
        ++packed.elements;
    }
    packed.groups = (packed.elements + 3) / 4;
    return packed;
}

__attribute__((target("avx512vnni,avx512vl"), noinline))
static void gemv(const struct prepared *p, int32_t result[CHANNELS])
{
    // VPDPBUSD: unsigned activations times signed weights. The base
    // correction subtracts 128 times the sum of weights in each output lane.
#define DOT(accum, group) _mm256_dpbusd_epi32( \
    accum, _mm256_set1_epi32((int32_t)p->activations[group]), \
    _mm256_loadu_si256((const __m256i *)p->weights[group]))
    __m256i a0 = _mm256_loadu_si256((const __m256i *)p->correction);
    __m256i a1 = _mm256_setzero_si256();
    __m256i a2 = _mm256_setzero_si256();
    __m256i a3 = _mm256_setzero_si256();
    unsigned group = 0;
    for (; group + 4 <= p->groups; group += 4) {
        a0 = DOT(a0, group);
        a1 = DOT(a1, group + 1);
        a2 = DOT(a2, group + 2);
        a3 = DOT(a3, group + 3);
    }
    __m256i accum = _mm256_add_epi32(_mm256_add_epi32(a0, a1), _mm256_add_epi32(a2, a3));
    for (; group < p->groups; ++group) {
        const __m256i a = _mm256_set1_epi32((int32_t)p->activations[group]);
        const __m256i w = _mm256_loadu_si256((const __m256i *)p->weights[group]);
        accum = _mm256_dpbusd_epi32(accum, a, w);
    }
    _mm256_storeu_si256((__m256i *)result, accum);
#undef DOT
}

static uint64_t now(void)
{
    struct timespec time;
    if (clock_gettime(CLOCK_MONOTONIC, &time) != 0) {
        perror("clock_gettime");
        exit(EXIT_FAILURE);
    }
    return (uint64_t)time.tv_sec * 1000000000 + (uint64_t)time.tv_nsec;
}

static int benchmark(const char *mode, const struct prepared *p,
                     const int32_t expected[CHANNELS])
{
    enum { REPEATS = 200000, SAMPLES = 7 };
    int32_t result[CHANNELS];
    gemv(p, result);
    if (memcmp(result, expected, sizeof result) != 0) {
        fprintf(stderr, "%s SIMD result differs from the scalar oracle\n", mode);
        return 1;
    }
    for (unsigned warm = 0; warm < 10000; ++warm) {
        gemv(p, result);
        __asm__ volatile("" : : "m"(result) : "memory");
    }
    for (unsigned sample = 0; sample < SAMPLES; ++sample) {
        const uint64_t begin = now();
        for (unsigned rep = 0; rep < REPEATS; ++rep) {
            gemv(p, result);
            __asm__ volatile("" : : "m"(result) : "memory");
        }
        const uint64_t elapsed = now() - begin;
        if (memcmp(result, expected, sizeof result) != 0)
            return 1;
        printf("%s %u %.3f\n", mode, p->elements, (double)elapsed / REPEATS);
    }
    return 0;
}

int main(void)
{
    if (!__builtin_cpu_supports("avx512vnni") || !__builtin_cpu_supports("avx512vl")) {
        fputs("AVX-512 VNNI and AVX-512 VL are needed for this benchmark\n", stderr);
        return 1;
    }

    int8_t a[FEATURES], w[FEATURES][CHANNELS];
    if (fread(a, 1, sizeof a, stdin) != sizeof a ||
        fread(w, 1, sizeof w, stdin) != sizeof w || getchar() != EOF || ferror(stdin)) {
        fputs("Expected exactly 576 bytes of signed two's-complement inputs\n", stderr);
        return 1;
    }
    int32_t expected[CHANNELS] = {0};
    for (unsigned k = 0; k < FEATURES; ++k)
        for (unsigned n = 0; n < CHANNELS; ++n)
            expected[n] += (int32_t)a[k] * w[k][n];
    const struct prepared dense = prepare(a, w, 0);
    const struct prepared sparse = prepare(a, w, 1);
    return benchmark("dense", &dense, expected) || benchmark("compact", &sparse, expected);
}
