#include "Vvexim_tcu_top.h"
#include "verilated.h"

#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdlib>
#include <deque>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

using Beat = std::array<uint8_t, 16>;
constexpr int Tile = 16;

struct Problem {
    std::string name;
    int m, n, k;
    bool convolution = false;
    int scale = 7;
    unsigned shift = 12;
};

struct Command {
    unsigned read_address;
    unsigned write_address;
    bool first_k, final_k;
};

static uint64_t half(const Beat &word, int offset)
{
    uint64_t out = 0;
    for (int i = 0; i < 8; ++i)
        out |= uint64_t(word[offset + i]) << (8 * i);
    return out;
}

static int8_t sample(uint32_t index)
{
    uint32_t x = index + 0x12345u;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    return int8_t(x >> 24);
}

static int32_t bias(int column)
{
    return (column % Tile) * 113 - 603;
}

static uint8_t requantize(int32_t sum, int col, int scale, unsigned shift)
{
    const uint32_t biased = uint32_t(sum) + uint32_t(bias(col));
    const int64_t relu = biased < (UINT32_C(1) << 31) ? biased : 0;
    const int64_t product = relu * scale;
    // Shift exactly like arithmetic two's-complement right shift.
    const int64_t divisor = INT64_C(1) << shift;
    const int64_t rounded = product >= 0 ? product / divisor :
                            -((-product + divisor - 1) / divisor);
    return uint8_t(int8_t(std::clamp<int64_t>(rounded, -128, 127)));
}

class Fixture {
public:
    explicit Fixture(const Problem &p) : problem(p), a(p.m * p.k), b(p.k * p.n)
    {
        if (p.convolution) {
            for (int m = 0; m < p.m; ++m) {
                for (int k = 0; k < p.k; ++k) {
                    const int x = m % 32 + k / 64 % 3 - 1;
                    const int y = m / 32 + k / 192 - 1;
                    const int channel = k % 64;
                    a[m * p.k + k] = (x >= 0 && x < 32 && y >= 0 && y < 32) ?
                        sample(uint32_t((y * 32 + x) * 64 + channel)) : 0;
                }
            }
        } else {
            for (size_t i = 0; i < a.size(); ++i)
                a[i] = sample(uint32_t(i));
        }
        for (size_t i = 0; i < b.size(); ++i)
            b[i] = sample(uint32_t(i + 177777));
        int destination = 0;
        for (int m = 0; m < p.m; m += Tile) {
            for (int n = 0; n < p.n; n += Tile) {
                for (int k = 0; k < p.k; k += Tile) {
                    commands.push_back({unsigned(memory.size()), unsigned(destination),
                                        k == 0, k + Tile == p.k});
                    for (int i = 0; i < Tile; ++i) {
                        Beat word{};
                        for (int j = 0; j < Tile; ++j)
                            word[j] = uint8_t(a[(m+i)*p.k+k+j]);
                        memory.push_back(word);
                    }
                    for (int i = 0; i < Tile; ++i) {
                        Beat word{};
                        for (int j = 0; j < Tile; ++j)
                            word[j] = uint8_t(b[(k+i)*p.n+n+j]);
                        memory.push_back(word);
                    }
                }
                for (int i = 0; i < Tile; ++i) {
                    Beat gold{};
                    for (int j = 0; j < Tile; ++j) {
                        int32_t sum = 0;
                        for (int k = 0; k < p.k; ++k)
                            sum += int32_t(a[(m+i)*p.k+k]) * int32_t(b[k*p.n+n+j]);
                        gold[j] = requantize(sum, n+j, p.scale, p.shift);
                    }
                    expected.push_back(gold);
                    ++destination;
                }
            }
        }
    }

    Problem problem;
    std::vector<int8_t> a, b;
    std::vector<Beat> memory, expected;
    std::vector<Command> commands;
};

static void tick(Vvexim_tcu_top &dut)
{
    dut.clk = 1;
    dut.eval();
    dut.clk = 0;
    dut.eval();
}

static void execute(const Fixture &fixture)
{
    const auto &p = fixture.problem;
    Vvexim_tcu_top dut;
    dut.clk = 0;
    dut.rst = 1;
    tick(dut);
    dut.rst = 0;
    for (int i = 0; i < Tile; ++i) {
        dut.config_valid = 1;
        dut.config_index = i;
        dut.config_bias = uint32_t(bias(i));
        tick(dut);
    }
    dut.config_valid = 0;
    dut.begin_job = 1;
    tick(dut);
    dut.begin_job = 0;

    struct Response { unsigned addr; uint64_t when; };
    std::deque<Response> responses;
    size_t loading = 0, executing = 0, written = 0;
    uint64_t cycle = 0, read_beats = 0, writes_stalled = 0;
    uint64_t execute_until = 0, overlapping_reads = 0, overlapping_writes = 0;
    while (!dut.done) {
        if (++cycle > fixture.commands.size() * 250 + 500)
            throw std::runtime_error(p.name + " timed out");
        dut.load_cmd = 0;
        dut.sys_cmd = 0;
        dut.store_cmd = 0;
        if (loading < fixture.commands.size()) {
            const auto &cmd = fixture.commands[loading];
            dut.load_cmd = (cmd.read_address << 8) |
                           ((unsigned(loading) & 63) << 2) |
                           ((unsigned(loading) & 1) << 1) | 1;
        }
        if (executing < fixture.commands.size()) {
            const auto &cmd = fixture.commands[executing];
            dut.sys_cmd = ((unsigned(executing) & 63) << 5) |
                          ((unsigned(executing) & 1) << 4) |
                          (unsigned(executing + 1 == fixture.commands.size()) << 3) |
                          (unsigned(cmd.final_k) << 2) | (unsigned(cmd.first_k) << 1) | 1;
            dut.store_cmd = cmd.write_address << 1;
        }
        dut.vec_cmd = (p.shift << 8) | uint8_t(p.scale);
        dut.dma_rd_ready = cycle % 7 != 0;
        dut.dma_wr_ready = cycle % 11 != 0;
        dut.dma_rsp_valid = !responses.empty() && responses.front().when <= cycle;
        if (dut.dma_rsp_valid) {
            const Beat &word = fixture.memory.at(responses.front().addr);
            dut.dma_rsp_lo = half(word, 0);
            dut.dma_rsp_hi = half(word, 8);
        }
        dut.eval();
        const bool executing_in_background = cycle <= execute_until;
        if ((dut.load_cmd & 1) && dut.load_ready)
            ++loading;
        if ((dut.sys_cmd & 1) && dut.sys_ready) {
            ++executing;
            execute_until = cycle + 78;
        }
        if (dut.dma_rsp_valid && dut.dma_rsp_ready) {
            overlapping_reads += executing_in_background;
            responses.pop_front();
        }
        if (dut.dma_rd_valid && dut.dma_rd_ready) {
            if (dut.dma_rd_address != read_beats)
                throw std::runtime_error("Unexpected DMA read address");
            responses.push_back({dut.dma_rd_address, cycle + 5 + (read_beats % 3)});
            ++read_beats;
        }
        if (dut.dma_wr_valid && !dut.dma_wr_ready)
            ++writes_stalled;
        if (dut.dma_wr_valid && dut.dma_wr_ready) {
            overlapping_writes += executing_in_background;
            if (dut.dma_wr_address != written || written >= fixture.expected.size())
                throw std::runtime_error("Unexpected DMA write address");
            const Beat &gold = fixture.expected[written];
            if (dut.dma_wr_lo != half(gold, 0) || dut.dma_wr_hi != half(gold, 8)) {
                std::cerr << p.name << " output beat " << written << " got "
                          << std::hex << dut.dma_wr_lo << ' ' << dut.dma_wr_hi << " expected "
                          << half(gold, 0) << ' ' << half(gold, 8) << std::dec << '\n';
                throw std::runtime_error("Bit-exact comparison failed");
            }
            ++written;
        }
        tick(dut);
    }
    if (loading != fixture.commands.size() || executing != loading || !responses.empty() ||
        read_beats != fixture.memory.size() || written != fixture.expected.size() ||
        dut.pmu_total_cycles != cycle || dut.pmu_dma_read_bytes != read_beats * Tile ||
        dut.pmu_dma_write_bytes != written * Tile ||
        dut.pmu_mac_active_cycles != executing * 46 || dut.busy)
        throw std::runtime_error("PMU or completion mismatch");
    if (overlapping_reads == 0 || (p.m > Tile && overlapping_writes == 0))
        throw std::runtime_error("The workload did not exercise overlapped transfers");
    std::cout << "CASE " << p.name << ' ' << p.m << ' ' << p.n << ' ' << p.k << ' '
              << dut.pmu_total_cycles << ' ' << dut.pmu_mac_active_cycles << ' '
              << dut.pmu_dma_read_bytes << ' ' << dut.pmu_dma_write_bytes << ' '
              << writes_stalled << ' ' << overlapping_reads << ' ' << overlapping_writes << '\n';
}

int main(int argc, char **argv)
{
    Verilated::commandArgs(argc, argv);
    try {
        execute(Fixture({"edge", 16, 16, 32, false, -5, 11}));
        if (argc < 2 || std::string(argv[1]) != "--quick") {
            execute(Fixture({"mlp", 128, 128, 128}));
            execute(Fixture({"qkv", 512, 512, 64}));
            execute(Fixture({"conv3x3", 1024, 64, 576, true}));
        }
        std::cout << "PASS\n";
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return EXIT_FAILURE;
    }
}
