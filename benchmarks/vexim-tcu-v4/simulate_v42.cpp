#include "Vvexim_tcu_v42_mesh.h"
#include "verilated.h"
#ifdef TCU5_V51
#include "../vexim-tcu-v5/activity_v51.hpp"
#include "../vexim-tcu-v5/stream_epilogue_v51.hpp"
#include <memory>
#endif

#include <algorithm>
#include <array>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string_view>
#include <vector>

namespace {
constexpr unsigned prefetch = 1, dma_load_async = 2, barrier = 3, execute = 4;
constexpr unsigned resident_a = 1, resident_output = 2, resident_b = 4;
constexpr unsigned pin_local_b = 8, weight_stationary = 16;
// Behavioral LPDDR5-to-L2 transfer rate at the RTL reference clock.
constexpr unsigned l2_refill_bytes_per_cycle = 32;
constexpr unsigned l2_slot_bytes = 288 * 1024;
#ifdef TCU5_TILE32
constexpr unsigned tiles = 1, tile_side = 32;
#else
constexpr unsigned tiles = 4, tile_side = 16;
#endif
constexpr unsigned outputs_per_frame = tiles * tile_side;
constexpr unsigned output_beat_bytes = tile_side * sizeof(int32_t);

uint32_t word(std::istream& stream, unsigned width = 4) {
    uint32_t value = 0;
    for (unsigned i = 0; i < width; ++i) {
        int byte = stream.get();
        if (byte == EOF) throw std::runtime_error("truncated VXM command stream");
        value |= uint32_t(byte) << (8 * i);
    }
    return value;
}

struct Beat {
    unsigned bank, address;
    std::array<uint32_t, 4> data;
};
using Stream = std::vector<Beat>;

Stream read_stream(std::istream& program, bool weights) {
    unsigned count = word(program);
    if (!count || count > 4096) throw std::runtime_error("invalid operand stream length");
    Stream beats(count);
    for (auto& beat : beats) {
        beat.address = word(program, 2);
        beat.bank = word(program, 1);
        if (beat.address >= 1152 || beat.bank > 3 || (beat.bank >= 2) != weights ||
            (beat.address >= 1024 && beat.bank != (weights ? 3u : 0u)))
            throw std::runtime_error("invalid SRAM destination");
        for (auto& data : beat.data) data = word(program);
    }
    return beats;
}

struct Frame { unsigned slot, row, col; };
struct Panel {
    unsigned row, col;
    std::vector<Stream> a, b;
    std::vector<Frame> frames;
    uint64_t bytes = 0, activation_bytes = 0;

    uint64_t refill_bytes(unsigned residency) const {
        return ((residency & resident_a) ? 0 : activation_bytes) +
               ((residency & resident_b) ? 0 : bytes - activation_bytes);
    }

    uint64_t refill_cycles(unsigned residency) const {
        return (refill_bytes(residency) + l2_refill_bytes_per_cycle - 1) / l2_refill_bytes_per_cycle;
    }
};

std::vector<Panel> read_panels(std::istream& program, unsigned m, unsigned n,
                               unsigned panel_rows, unsigned panel_cols, unsigned residency) {
    std::vector<Panel> panels;
    unsigned slot = 0;
    const bool stationary = residency & weight_stationary;
    const bool pin_weights = residency & pin_local_b;
    const unsigned row_groups = (m + panel_rows - 1) / panel_rows;
    const unsigned col_groups = (n + panel_cols - 1) / panel_cols;
    for (unsigned outer = 0; outer < (stationary ? col_groups : row_groups); ++outer) {
        for (unsigned inner = 0; inner < (stationary ? row_groups : col_groups); ++inner) {
            const unsigned row = (stationary ? inner : outer) * panel_rows;
            const unsigned col = (stationary ? outer : inner) * panel_cols;
            if (word(program) != prefetch) throw std::runtime_error("expected PREFETCH");
            Panel panel{};
            panel.row = row;
            panel.col = col;
            const unsigned rows = (std::min(m - row, panel_rows) + 31) / 32;
            const unsigned cols = (std::min(n - col, panel_cols) + 31) / 32;
            for (unsigned i = 0; i < rows * 2; ++i) panel.a.push_back(read_stream(program, false));
            for (unsigned i = 0; i < cols * 2; ++i) panel.b.push_back(read_stream(program, true));
            for (const auto& stream : panel.a) panel.activation_bytes += stream.size() * 16;
            panel.bytes = panel.activation_bytes;
            for (const auto& stream : panel.b) panel.bytes += stream.size() * 16;
            if (panel.bytes > l2_slot_bytes) throw std::runtime_error("panel exceeds its L2 slot");
            for (unsigned index = 0; index < rows * cols; ++index) {
                const unsigned i = pin_weights ? index % rows : index / cols;
                const unsigned j = pin_weights ? index / rows : index % cols;
                if (word(program) != dma_load_async || word(program) != slot ||
                    word(program) != i * 32 || word(program) != j * 32 ||
                    word(program) != barrier || word(program) != slot ||
                    word(program) != execute || word(program) != slot)
                    throw std::runtime_error("invalid DMA_LOAD_ASYNC/BARRIER/EXEC sequence");
                panel.frames.push_back({slot, i * 32, j * 32});
                slot ^= 1;
            }
            panels.push_back(std::move(panel));
        }
    }
    return panels;
}

class Simulation {
public:
    Vvexim_tcu_v42_mesh dut;
#ifdef TCU5_V51
    TileActivity activity;
    std::unique_ptr<StreamEpilogue> epilogue;
#endif
    const unsigned m, n;
    const bool stall_output;
    std::vector<int32_t> output;
    std::vector<Frame> submitted;
    uint64_t cycles = 0, local_bytes = 0, external_bytes = 0, output_beats = 0, forwarded = 0;
    uint64_t scale_bytes = 0, enabled_rows = 0, load_overlap = 0, drain_overlap = 0;
    uint64_t retained_weight_bytes = 0;
#ifdef TCU5_V51
    uint64_t borrowed_scale_bytes = 0;
    uint64_t first_output_cycle = 0, last_output_cycle = 0;
#endif
    std::array<uint64_t, 4> phase{};
    std::array<unsigned, tiles> drained_frames{}, next_column{};
#ifdef TCU4_REGISTERED_IO
    unsigned previous_accepted = 0, previous_retired = 0;
    bool previous_dma_wait = true;
    std::array<bool, tiles> previous_pending{};
#endif

    Simulation(unsigned rows, unsigned columns, bool stall)
        : m(rows), n(columns), stall_output(stall), output(m * n) {}

    void low() {
        dut.clk = 0;
        dut.out_ready = stall_output && cycles % 257 < 192 ? 0 :
                        (tiles == 1 ? 1 : 15 ^ (1 << (cycles % 4)));
        dut.eval();
    }
    void reset() {
        dut.rst = 1;
        dut.cmd_valid = dut.load_valid = 0;
        low();
        dut.clk = 1;
        dut.eval();
        low();
        dut.rst = 0;
        low();
    }

    void tick(bool awaiting_dma = false) {
        unsigned accepted = dut.load_ready ? dut.load_valid : 0;
        unsigned retired = dut.out_valid & dut.out_ready;
#ifdef TCU5_V51
        activity.sample(dut, accepted);
#endif
#ifdef TCU4_REGISTERED_IO
        // The diagnostic outputs describe the cycle before this I/O handshake.
        load_overlap += dut.mac_issue && previous_accepted;
        drain_overlap += dut.mac_issue && previous_retired;
        const bool observed_dma_wait = previous_dma_wait;
        previous_accepted = accepted;
        previous_retired = retired;
        previous_dma_wait = awaiting_dma;
#else
        load_overlap += dut.mac_issue && accepted;
        drain_overlap += dut.mac_issue && retired;
        const bool observed_dma_wait = awaiting_dma;
#endif
        forwarded += __builtin_popcount(dut.forwarded);
        local_bytes += __builtin_popcount(accepted) * 16;
        for (unsigned lane = 0; lane < 8; ++lane)
            if ((accepted & (1 << lane)) && dut.load_addr[lane] >= 1024) scale_bytes += 16;
        for (unsigned i = 0; i < tiles; ++i) {
#ifdef TCU5_TILE32
            enabled_rows += __builtin_popcount(dut.row_enable);
            unsigned category = dut.cycle_phase;
#else
            enabled_rows += __builtin_popcount(dut.row_enable[i]);
            unsigned category = dut.cycle_phase[i];
#endif
            const bool pending = drained_frames[i] < submitted.size();
#ifdef TCU4_REGISTERED_IO
            const bool observed_pending = previous_pending[i];
            previous_pending[i] = pending;
#else
            const bool observed_pending = pending;
#endif
            if (category == 1 && !observed_dma_wait) category = observed_pending ? 2 : 3;
            ++phase[category];
            if (!(retired & (1 << i))) continue;
#ifdef TCU5_TILE32
            const unsigned column = dut.out_col;
            const auto& beat = dut.out_data;
#else
            const unsigned column = dut.out_col[i];
            const auto& beat = dut.out_data[i];
#endif
            if (drained_frames[i] >= submitted.size() || column != next_column[i])
                throw std::runtime_error("out-of-order result column");
            const auto& frame = submitted[drained_frames[i]];
            unsigned col = frame.col + 16 * (i % 2) + next_column[i];
#ifdef TCU5_V51
            if (epilogue) epilogue->process(frame.row, col, beat);
#endif
            for (unsigned lane = 0; lane < tile_side; ++lane) {
                unsigned row = frame.row + 16 * (i / 2) + lane;
                if (row < m && col < n) output[row * n + col] = static_cast<int32_t>(beat[lane]);
            }
            if (++next_column[i] == tile_side) {
                next_column[i] = 0;
                ++drained_frames[i];
            }
#ifdef TCU5_V51
            if (!output_beats) first_output_cycle = cycles;
            last_output_cycle = cycles;
#endif
            ++output_beats;
        }
        ++cycles;
        dut.clk = 1;
        dut.eval();
        low();
    }

    void upload(const Panel& panel, Frame frame, bool reuse_b) {
        std::array<const Stream*, 4> streams{&panel.a[frame.row / 16], &panel.a[frame.row / 16 + 1],
                                            &panel.b[frame.col / 16], &panel.b[frame.col / 16 + 1]};
        std::array<unsigned, 4> next{};
        std::array<unsigned, 4> end{};
        for (unsigned stream = 0; stream < 4; ++stream) end[stream] = streams[stream]->size();
#ifdef TCU5_V51
        std::array<unsigned, 2> next_scale{};
        for (unsigned stream = 0; stream < 2; ++stream) {
            const auto& beats = *streams[stream];
            auto scale_start = std::find_if(beats.begin(), beats.end(),
                                            [](const Beat& beat) { return beat.address >= 1024; });
            next_scale[stream] = end[stream] = scale_start - beats.begin();
        }
#endif
        if (reuse_b) {
            next[2] = streams[2]->size();
            next[3] = streams[3]->size();
            retained_weight_bytes += (next[2] + next[3]) * 16;
        }
        dut.load_slot = frame.slot;
        for (unsigned round = 0; ; ++round) {
            bool done = true;
            std::array<unsigned, 4> sent{};
            dut.load_valid = 0;
            auto send = [&](unsigned lane, const Beat& beat) {
                dut.load_valid |= 1 << lane;
                dut.load_bank[lane] = beat.bank;
                dut.load_addr[lane] = beat.address;
                for (unsigned w = 0; w < 4; ++w) dut.load_data[lane][w] = beat.data[w];
            };
            for (unsigned stream = 0; stream < 4; ++stream) {
                const auto& beats = *streams[stream];
                unsigned offset = next[stream];
                if (offset == end[stream]) continue;
                done = false;
                // Same deterministic opportunity gaps as the baseline harness.
                if ((round + stream) % 17 == 5) continue;
                for (unsigned j = 0; j < 2 && offset + j < end[stream]; ++j) {
                    const Beat& beat = beats[offset + j];
                    const Beat& first = beats[offset];
                    if (j && first.bank == beat.bank && (first.address & 1) == (beat.address & 1)) break;
                    send(stream * 2 + j, beat);
                    ++sent[stream];
                }
            }
#ifdef TCU5_V51
            std::array<unsigned, 2> sent_scales{};
            unsigned borrowed = 0;
            for (unsigned strip = 0; strip < 2; ++strip) {
                const auto& beats = *streams[strip];
                const unsigned offset = next_scale[strip];
                if (offset == beats.size()) continue;
                done = false;
                if ((round + strip) % 17 == 5) continue;
                std::array<unsigned, 4> free_lanes{};
                unsigned free_count = 0;
                for (unsigned stream : {strip + 2, strip})
                    for (unsigned lane = sent[stream]; lane < 2; ++lane)
                        free_lanes[free_count++] = 2 * stream + lane;
                for (unsigned j = 0; j < std::min(2u, free_count) && offset + j < beats.size(); ++j) {
                    if (j && (beats[offset].address & 1) == (beats[offset + j].address & 1)) break;
                    const unsigned lane = free_lanes[j];
                    send(lane, beats[offset + j]);
                    ++sent_scales[strip];
                    borrowed += lane >= 4;
                }
            }
#endif
            low();
            if (done) return;
            if (round >= 20000) throw std::runtime_error("DMA_LOAD_ASYNC timed out");
            if (dut.load_ready) {
                for (unsigned s = 0; s < 4; ++s) next[s] += sent[s];
#ifdef TCU5_V51
                for (unsigned strip = 0; strip < 2; ++strip) next_scale[strip] += sent_scales[strip];
                borrowed_scale_bytes += 16 * borrowed;
#endif
            }
            tick(true);
        }
    }

    void launch(Frame frame) {
        dut.cmd_slot = frame.slot;
        dut.cmd_valid = 1;
        low();
        for (unsigned wait = 0; !dut.cmd_ready; ++wait) {
            if (wait >= 20000) throw std::runtime_error("BARRIER/EXEC timed out");
            tick();
        }
        if (dut.cmd_error) throw std::runtime_error("invalid execution command");
        submitted.push_back(frame);
        tick();
        dut.cmd_valid = 0;
        low();
    }

    void run(const std::vector<Panel>& panels, unsigned residency) {
        // One resident slot feeds the tile DMA while the other fills. Reuse
        // a slot only after its last tile upload has crossed its barrier.
        uint64_t ready = panels.front().refill_cycles(residency);
        std::array<unsigned, 2> weight_columns{~0u, ~0u};
        for (unsigned p = 0; p < panels.size(); ++p) {
            const auto& panel = panels[p];
            uint64_t next_ready = p + 1 == panels.size() ? 0 :
                std::max(ready, cycles) + panels[p + 1].refill_cycles(residency);
            while (cycles < ready) tick(true);
            external_bytes += panel.refill_bytes(residency);
            if (!(residency & weight_stationary)) weight_columns.fill(~0u);
            for (Frame frame : panel.frames) {
                const unsigned column = panel.col + frame.col;
                upload(panel, frame, (residency & pin_local_b) && weight_columns[frame.slot] == column);
                weight_columns[frame.slot] = column;
                launch({frame.slot, panel.row + frame.row, panel.col + frame.col});
            }
            ready = next_ready;
        }
        for (unsigned wait = 0; output_beats < submitted.size() * outputs_per_frame; ++wait) {
            if (wait >= 20000) throw std::runtime_error("output drain timed out");
            tick();
        }
    }
};
}  // namespace

int main(int argc, char** argv) {
    try {
        const bool stall = argc == 4 && std::string_view(argv[3]) == "--stall-output";
#ifdef TCU5_V51
        const bool stream_pack = argc == 5 && std::string_view(argv[3]) == "--stream-pack";
        const bool stream_gate = argc == 7 && std::string_view(argv[3]) == "--stream-swiglu";
#else
        constexpr bool stream_pack = false, stream_gate = false;
#endif
        if (argc != 3 && !stall && !stream_pack && !stream_gate)
            throw std::runtime_error("usage: simulate_v42 VXM5_TO_VXM9 OUTPUT_I32 [--stall-output|--stream-pack PACKED|--stream-swiglu UP BASE PACKED]");
        std::ifstream program(argv[1], std::ios::binary);
        const auto magic = word(program);
        constexpr uint32_t vxm5 = 0x354d5856, vxm6 = 0x364d5856, vxm7 = 0x374d5856;
        constexpr uint32_t vxm8 = 0x384d5856, vxm9 = 0x394d5856;
        if (magic != vxm5 && magic != vxm6 && magic != vxm7 && magic != vxm8 && magic != vxm9)
            throw std::runtime_error("invalid VXM header");
        unsigned m = word(program), n = word(program), k = word(program), padded = word(program);
        unsigned mode = word(program), block = word(program);
        int32_t base = static_cast<int32_t>(word(program));
        unsigned frames = word(program);
        const unsigned residency = magic != vxm5 ? word(program) : 0;
        const unsigned residency_mask = resident_a | resident_output |
            (magic >= vxm7 ? resident_b : 0) | (magic >= vxm8 ? pin_local_b : 0) |
            (magic == vxm9 ? weight_stationary : 0);
        const unsigned panel_rows = word(program);
        const unsigned panel_cols = magic == vxm9 ? word(program) : panel_rows;
        const bool valid_panel = magic == vxm9 ?
            (panel_rows >= 32 && panel_rows <= 512 && panel_rows % 32 == 0 && panel_cols == 32 &&
             (residency & (pin_local_b | weight_stationary)) == (pin_local_b | weight_stationary)) :
            (panel_rows == 128 || panel_rows == 256);
        if (!m || m > 4096 || !n || n > 4096 || !k || padded < k || padded > 2048 ||
            block != 16 || padded % 16 || (mode != 1 && mode != 2) || base < -512 || base > 511 ||
            frames != ((m + 31) / 32) * ((n + 31) / 32) || !valid_panel ||
            (residency & ~residency_mask))
            throw std::runtime_error("invalid VXM dimensions or residency");
        const auto panels = read_panels(program, m, n, panel_rows, panel_cols, residency);
        Simulation sim(m, n, stall);
#ifdef TCU5_V51
        if (stream_pack || stream_gate) {
            const int up_base = stream_gate ? std::stoi(argv[5]) : 0;
            if (up_base < -512 || up_base > 511) throw std::runtime_error("invalid Up exponent");
            sim.epilogue = std::make_unique<StreamEpilogue>(m, n, base, stream_gate ? argv[4] : "", up_base);
        }
#endif
        sim.dut.cmd_k = padded;
        sim.dut.cmd_mode = mode;
        sim.dut.cmd_block32 = 0;
        sim.dut.cmd_base = static_cast<uint32_t>(base) & 1023;
        sim.reset();
        sim.run(panels, residency);
        for (unsigned i = 0; i < sim.output.size(); ++i) {
            int32_t expected = static_cast<int32_t>(word(program));
            if (sim.output[i] != expected)
                throw std::runtime_error("RTL mismatch at element " + std::to_string(i) +
                    ": expected " + std::to_string(expected) + ", observed " + std::to_string(sim.output[i]));
        }
        if (program.peek() != EOF || sim.forwarded * 16 != sim.local_bytes || sim.submitted.size() != frames)
            throw std::runtime_error("invalid stream length or lost multicast");
        std::ofstream result(argv[2], std::ios::binary);
        for (uint32_t value : sim.output)
            for (unsigned i = 0; i < 4; ++i) result.put(char(value >> (8 * i)));
        if (!result) throw std::runtime_error("failed to save output");
#ifdef TCU5_V51
        const auto packed_blocks = sim.epilogue ? sim.epilogue->save(stream_pack ? argv[4] : argv[6]) : 0;
#endif
        std::cout << "{\"cycles\":" << sim.cycles << ",\"core_issue_cycles\":" << sim.phase[0]
                  << ",\"enabled_row_cycles\":" << sim.enabled_rows << ",\"dma_read_bytes\":" << sim.local_bytes
                  << ",\"multicast_bytes\":" << (tiles == 1 ? 0 : sim.forwarded * 16)
                  << ",\"dma_write_bytes\":" << sim.output_beats * output_beat_bytes
                  << ",\"lpddr_read_bytes\":" << sim.external_bytes
                  << ",\"lpddr_write_bytes\":" << ((residency & resident_output) ? 0 : sim.output_beats * output_beat_bytes)
                  << ",\"scale_bytes\":" << sim.scale_bytes << ",\"base\":" << base
                  << ",\"frames\":" << frames << ",\"padded_k\":" << padded
                  << ",\"l2_panels\":" << panels.size() << ",\"panel_side\":" << panel_rows
                  << ",\"l2_slot_bytes\":" << l2_slot_bytes << ",\"l2_refill_bytes_per_cycle\":" << l2_refill_bytes_per_cycle
                  << ",\"compute_active\":" << sim.phase[0] << ",\"dma_load_stall\":" << sim.phase[1]
                  << ",\"drain_stall\":" << sim.phase[2] << ",\"ctrl_overhead\":" << sim.phase[3]
                  << ",\"dma_compute_overlap_cycles\":" << sim.load_overlap
                  << ",\"drain_compute_overlap_cycles\":" << sim.drain_overlap
                  << ",\"compared_outputs\":" << sim.output.size();
        if (residency & pin_local_b) std::cout << ",\"retained_weight_bytes\":" << sim.retained_weight_bytes;
        if (magic == vxm9) std::cout << ",\"panel_rows\":" << panel_rows << ",\"panel_cols\":" << panel_cols;
#ifdef TCU5_V51
        std::cout << ",\"borrowed_scale_bytes\":" << sim.borrowed_scale_bytes
                  << ",\"streamed_packed_blocks\":" << packed_blocks
                  << ",\"first_output_cycle\":" << sim.first_output_cycle
                  << ",\"last_output_cycle\":" << sim.last_output_cycle << ",\"switching_activity\":";
        sim.activity.write_json(std::cout, sim.cycles);
#endif
        std::cout << "}\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
