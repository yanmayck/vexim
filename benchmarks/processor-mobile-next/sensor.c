#include <stdint.h>

void fill_samples(int32_t samples[256], uint32_t seed)
{
    for (uint32_t i = 0; i < 256; ++i) {
        seed ^= seed << 13;
        seed ^= seed >> 17;
        seed ^= seed << 5;
        samples[i] = (int32_t)(seed >> 22) - 512;
    }
}

#if !OFFLOAD
static uint32_t rolling_filter(const int32_t samples[256])
{
    int32_t sum = 0;
    uint32_t report = 0;
    for (uint32_t i = 0; i < 256; ++i) {
        sum += samples[i];
        if (i >= 32)
            sum -= samples[i - 32];
        if (sum > 512 || sum < -512)
            report = (report << 1) ^ (uint32_t)sum;
    }
    return report ^ (uint32_t)sum;
}
#endif

#if OVERLAP
static uint32_t auxiliary_digest(const int32_t samples[256])
{
    uint32_t acc = 0;
    for (uint32_t i = 0; i < 256; ++i)
        acc = ((acc << 3) | (acc >> 29)) ^ (uint32_t)samples[i];
    return acc;
}
#endif

#if !NATIVE
static volatile uint32_t *const mailbox = (volatile uint32_t *)0x20000000u;
#endif

#if OFFLOAD
static void start_dma(uint32_t base, uint32_t length)
{
    mailbox[4] = base;
    mailbox[5] = length;
    mailbox[6] = 1;
}

static uint32_t dma_result(void)
{
    uint32_t status;
    do {
        status = mailbox[6];
    } while (status & 1u);
    return status == 2 ? mailbox[7] : 0xbad0bad0u;
}
#endif

uint32_t process_frame(const int32_t samples[256])
{
#if OFFLOAD
    start_dma((uint32_t)(uintptr_t)samples, 256);
#if OVERLAP
    uint32_t aux = auxiliary_digest(samples);
    return dma_result() ^ aux;
#else
    return dma_result();
#endif
#else
    uint32_t result = rolling_filter(samples);
#if OVERLAP
    result ^= auxiliary_digest(samples);
#endif
    return result;
#endif
}

#if !NATIVE
uint32_t workload(uint32_t seed)
{
    int32_t samples[256];
    fill_samples(samples, seed);
#if OFFLOAD
    // Probe three rejected commands before opening the measurement window.
    const uint32_t base = (uint32_t)(uintptr_t)samples;
    start_dma(base + 1, 256);
    if (mailbox[6] != 4) return 0xbad00001u;
    start_dma(base, 257);
    if (mailbox[6] != 4) return 0xbad00002u;
    start_dma(0x100007fcu, 2);
    if (mailbox[6] != 4) return 0xbad00003u;
#endif
    // The cold input frame is populated before the measured CPU/MMIO work.
    mailbox[0] = 0;
    return process_frame(samples);
}
#endif
