#include "Vvexim_tcu_v2.h"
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

struct Panel {
    unsigned src, dst;
    int rows, cols;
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
        const int rows = p.m / Tile, cols = p.n / Tile;
        const int rows_per_panel = std::min({rows, 4096 / p.k, (p.k == 128 || p.k == 512) ? 4 : 8});
        const int cols_per_panel = std::min({cols, 4096 / p.k, 16});
        for (int m0 = 0; m0 < rows; m0 += rows_per_panel) {
            for (int n0 = 0; n0 < cols; n0 += cols_per_panel) {
                const int mr = std::min(rows_per_panel, rows - m0);
                const int nc = std::min(cols_per_panel, cols - n0);
                panels.push_back({unsigned(memory.size()), unsigned(expected.size()), mr, nc});
                for (int i = 0; i < mr; ++i) {
                    for (int k = 0; k < p.k; ++k) {
                        Beat word{};
                        for (int lane = 0; lane < Tile; ++lane)
                            word[lane] = uint8_t(a[((m0+i)*Tile+lane)*p.k+k]);
                        memory.push_back(word);
                    }
                }
                for (int j = 0; j < nc; ++j) {
                    for (int k = 0; k < p.k; ++k) {
                        Beat word{};
                        for (int lane = 0; lane < Tile; ++lane)
                            word[lane] = uint8_t(b[k*p.n+(n0+j)*Tile+lane]);
                        memory.push_back(word);
                    }
                }
                for (int i = 0; i < mr; ++i) {
                    for (int j = 0; j < nc; ++j) {
                        for (int r = 0; r < Tile; ++r) {
                            Beat gold{};
                            for (int c = 0; c < Tile; ++c) {
                                const int m = (m0+i)*Tile+r, n = (n0+j)*Tile+c;
                                int32_t sum = 0;
                                for (int k = 0; k < p.k; ++k)
                                    sum += int32_t(a[m*p.k+k]) * int32_t(b[k*p.n+n]);
                                gold[c] = requantize(sum, n, p.scale, p.shift);
                            }
                            expected.push_back(gold);
                        }
                    }
                }
            }
        }
    }

    Problem problem;
    std::vector<int8_t> a, b;
    std::vector<Beat> memory, expected;
    std::vector<Panel> panels;
};

static void advance_half_cycle(Vvexim_tcu_v2 &dut)
{
    auto *context = dut.contextp();
    const uint64_t target = context->time() + 25;
    while (dut.eventsPending() && dut.nextTimeSlot() < target) {
        context->time(dut.nextTimeSlot());
        dut.eval();
    }
    context->time(target);
    dut.eval();
}

static void tick(Vvexim_tcu_v2 &dut)
{
    dut.clk = 1;
    dut.eval();
    advance_half_cycle(dut);
    dut.clk = 0;
    dut.eval();
    advance_half_cycle(dut);
}

static void execute(Vvexim_tcu_v2 &dut, const Fixture &fixture)
{
    const auto &p = fixture.problem;
    for (int i = 0; i < Tile; ++i) {
        dut.config_valid = 1;
        dut.config_index = i;
        dut.config_bias = uint32_t(bias(i));
        tick(dut);
    }
    dut.config_valid = 0;
    dut.config_scale = uint8_t(p.scale);
    dut.config_shift = p.shift;
    dut.begin_job = 1;
    tick(dut);
    dut.begin_job = 0;

    if (p.name == "edge") {
        dut.panel_valid = 1;
        dut.panel_k = 32;
        dut.panel_rows = dut.panel_cols = 1;
        dut.panel_a_beats = 31; // Mismatched size for this shape.
        dut.panel_b_beats = 32;
        dut.eval();
        if (!dut.panel_ready || !dut.panel_error)
            throw std::runtime_error("Malformed descriptor was accepted");
        tick(dut);
        if (dut.dma_rd_valid)
            throw std::runtime_error("Rejected descriptor launched a DMA read");
        dut.panel_valid = 0;
    }

    struct Response { unsigned addr; uint64_t when; };
    std::deque<Response> responses;
    size_t loading = 0, written = 0;
    uint64_t cycle = p.name == "edge" ? 1 : 0, read_beats = 0, writes_stalled = 0;
    uint64_t compute = 0, overlapping_reads = 0, overlapping_writes = 0;
    const uint64_t useful_cycles = uint64_t(p.m/Tile) * (p.n/Tile) * p.k;
    while (!dut.done) {
        if (++cycle > useful_cycles * 8 + 500)
            throw std::runtime_error(p.name + " timed out");
        dut.panel_valid = loading < fixture.panels.size();
        if (dut.panel_valid) {
            const auto &panel = fixture.panels[loading];
            dut.panel_src = panel.src;
            dut.panel_dst = panel.dst;
            dut.panel_k = p.k;
            dut.panel_rows = panel.rows;
            dut.panel_cols = panel.cols;
            dut.panel_a_beats = panel.rows * p.k;
            dut.panel_b_beats = panel.cols * p.k;
            dut.panel_last = loading + 1 == fixture.panels.size();
        }
        dut.dma_rd_ready = cycle % 7 != 0;
        dut.dma_wr_ready = cycle % 11 != 0;
        dut.dma_rsp_valid = !responses.empty() && responses.front().when <= cycle;
        if (dut.dma_rsp_valid) {
            const Beat &word = fixture.memory.at(responses.front().addr);
            dut.dma_rsp_lo = half(word, 0);
            dut.dma_rsp_hi = half(word, 8);
        }
        dut.eval();
        const bool executing_in_background = dut.mac_valid;
        compute += executing_in_background;
        if (dut.panel_error)
            throw std::runtime_error("Panel rejected");
        if (dut.panel_valid && dut.panel_ready)
            ++loading;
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
    if (loading != fixture.panels.size() || !responses.empty() ||
        read_beats != fixture.memory.size() || written != fixture.expected.size() ||
        dut.pmu_total_cycles != cycle || dut.pmu_dma_read_bytes != read_beats * Tile ||
        dut.pmu_dma_write_bytes != written * Tile || dut.pmu_compute_cycles != compute ||
        compute != useful_cycles || compute + dut.pmu_fill_drain_cycles + dut.pmu_stall_cycles != cycle ||
        dut.busy)
        throw std::runtime_error("PMU or completion mismatch");
    if (fixture.panels.size() > 1 && (overlapping_reads == 0 || overlapping_writes == 0))
        throw std::runtime_error("The workload did not exercise overlapped transfers");
    std::cout << "CASE " << p.name << ' ' << p.m << ' ' << p.n << ' ' << p.k << ' '
              << dut.pmu_total_cycles << ' ' << dut.pmu_compute_cycles << ' '
              << dut.pmu_fill_drain_cycles << ' ' << dut.pmu_stall_cycles << ' '
              << dut.pmu_dma_read_bytes << ' ' << dut.pmu_dma_write_bytes << ' '
              << writes_stalled << ' ' << overlapping_reads << ' ' << overlapping_writes << '\n';
    if (p.name.rfind("edge", 0) != 0 && compute * 4 <= cycle * 3)
        throw std::runtime_error("Useful occupancy did not exceed 75%");
}

int main(int argc, char **argv)
{
    Verilated::commandArgs(argc, argv);
    try {
        Vvexim_tcu_v2 dut;
        dut.clk = 0;
        dut.rst = 1;
        tick(dut);
        dut.rst = 0;
        execute(dut, Fixture({"edge", 16, 16, 32, false, -5, 11}));
        if (argc < 2 || std::string(argv[1]) != "--quick") {
            execute(dut, Fixture({"edge16", 16, 32, 16, false, -128, 40}));
            execute(dut, Fixture({"edge4096", 16, 16, 4096}));
            execute(dut, Fixture({"gemm-k512", 128, 128, 512}));
            execute(dut, Fixture({"mlp", 128, 128, 128}));
            execute(dut, Fixture({"qkv", 512, 512, 64}));
            execute(dut, Fixture({"conv3x3", 1024, 64, 576, true}));
        }
        std::cout << "PASS\n";
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return EXIT_FAILURE;
    }
}
