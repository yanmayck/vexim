#define _POSIX_C_SOURCE 200809L

#include <immintrin.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { M = 4, N = 8, K = 64, GROUPS = K / 4 };

struct packed_gemm {
    uint32_t activations[GROUPS][M];
    int8_t weights[GROUPS][N][4];
    int32_t bias_correction[N];
    unsigned active;
};

static struct packed_gemm pack(const int8_t a[K][M], const int8_t b[K][N], int compact)
{
    struct packed_gemm packed = {0};
    for (unsigned k = 0; k < K; ++k) {
        int nonzero = 0;
        for (unsigned n = 0; n < N; ++n)
            nonzero |= b[k][n] != 0;
        if (compact && !nonzero)
            continue;

        const unsigned group = packed.active / 4;
        const unsigned lane = packed.active % 4;
        for (unsigned m = 0; m < M; ++m) {
            const uint8_t biased = (uint8_t)((int)a[k][m] + 128);
            packed.activations[group][m] |= (uint32_t)biased << (8 * lane);
        }
        for (unsigned n = 0; n < N; ++n) {
            packed.weights[group][n][lane] = b[k][n];
            packed.bias_correction[n] -= (int32_t)b[k][n] * 128;
        }
        ++packed.active;
    }
    return packed;
}

__attribute__((target("avx512vnni,avx512vl"), noinline))
static void gemm(const struct packed_gemm *p, int32_t c[M][N])
{
    const __m256i correction = _mm256_loadu_si256((const __m256i *)p->bias_correction);
    __m256i accum[M] = {correction, correction, correction, correction};

    for (unsigned g = 0; g < (p->active + 3) / 4; ++g) {
        const __m256i b = _mm256_loadu_si256((const __m256i *)p->weights[g]);
        for (unsigned m = 0; m < M; ++m) {
            const __m256i a = _mm256_set1_epi32((int32_t)p->activations[g][m]);
            accum[m] = _mm256_dpbusd_epi32(accum[m], a, b);
        }
    }
    for (unsigned m = 0; m < M; ++m)
        _mm256_storeu_si256((__m256i *)c[m], accum[m]);
}

static uint64_t now_ns(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        perror("clock_gettime");
        exit(EXIT_FAILURE);
    }
    return (uint64_t)ts.tv_sec * UINT64_C(1000000000) + (uint64_t)ts.tv_nsec;
}

static int measure(const char *mode, const int8_t a[K][M], const int8_t b[K][N],
                   int compact, int prepare_each, const int32_t expected[M][N])
{
    enum { SAMPLES = 7, REPEATS = 200000 };
    struct packed_gemm packed = pack(a, b, compact);
    const unsigned active = packed.active;
    int32_t c[M][N];
    gemm(&packed, c);
    if (memcmp(expected, c, sizeof c) != 0) {
        fprintf(stderr, "%s output failed the scalar reference\n", mode);
        return 1;
    }
    for (unsigned warm = 0; warm < 10000; ++warm) {
        if (prepare_each)
            packed = pack(a, b, compact);
        gemm(&packed, c);
        __asm__ volatile("" : : "m"(c) : "memory");
    }
    for (unsigned s = 0; s < SAMPLES; ++s) {
        const uint64_t begin = now_ns();
        for (unsigned r = 0; r < REPEATS; ++r) {
            if (prepare_each)
                packed = pack(a, b, compact);
            gemm(&packed, c);
            __asm__ volatile("" : : "m"(c) : "memory");
        }
        const uint64_t elapsed = now_ns() - begin;
        if (memcmp(expected, c, sizeof c) != 0)
            return 1;
        printf("%s %u %.3f\n", mode, active, (double)elapsed / REPEATS);
    }
    return 0;
}

int main(void)
{
    if (!__builtin_cpu_supports("avx512vnni") || !__builtin_cpu_supports("avx512vl")) {
        fputs("This reference requires AVX-512 VNNI and VL\n", stderr);
        return 1;
    }
    int8_t a[K][M], b[K][N];
    if (fread(a, 1, sizeof a, stdin) != sizeof a ||
        fread(b, 1, sizeof b, stdin) != sizeof b || getchar() != EOF || ferror(stdin)) {
        fputs("Expected exactly 768 bytes (K-major INT8 A then B)\n", stderr);
        return 1;
    }

    int32_t reference[M][N] = {0};
    for (unsigned k = 0; k < K; ++k)
        for (unsigned m = 0; m < M; ++m)
            for (unsigned n = 0; n < N; ++n)
                reference[m][n] += (int32_t)a[k][m] * b[k][n];

    return measure("dense", a, b, 0, 0, reference) ||
           measure("compact", a, b, 1, 0, reference) ||
           measure("dense_pack_and_compute", a, b, 0, 1, reference) ||
           measure("compact_pack_and_compute", a, b, 1, 1, reference);
}
