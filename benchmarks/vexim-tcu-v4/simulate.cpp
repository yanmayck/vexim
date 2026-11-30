#include "Vvexim_tcu_v4_mesh.h"
#include "verilated.h"

#include <array>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

static uint32_t read_word(std::istream& input, unsigned bytes = 4) {
    uint32_t result = 0;
    for (unsigned i = 0; i < bytes; ++i) {
        int byte = input.get();
        if (byte == EOF) throw std::runtime_error("truncated command stream");
        result |= uint32_t(byte) << (8 * i);
    }
    return result;
}

struct Beat {
    uint32_t address;
    uint32_t bank;
    std::array<uint32_t, 4> words;
};

struct Simulation {
    Vvexim_tcu_v4_mesh dut;
    uint64_t cycles = 0, core_issue_cycles = 0, enabled_rows = 0;
    uint64_t input_beats = 0, forwarded = 0, output_beats = 0, scale_beats = 0;
#ifdef TCU4_PROFILE
    std::array<uint64_t, 4> phase{};
    bool uploading = false;
#endif

    void low() {
        dut.clk = 0;
        dut.eval();
    }
    void edge() {
#ifdef TCU4_PROFILE
        for (int i = 0; i < 4; ++i) ++phase[uploading ? 1 : dut.cycle_phase[i]];
#endif
        forwarded += __builtin_popcount(dut.forwarded);
        core_issue_cycles += __builtin_popcount(dut.mac_issue);
        for (int i = 0; i < 4; ++i) enabled_rows += __builtin_popcount(dut.row_enable[i]);
        ++cycles;
        dut.clk = 1;
        dut.eval();
        low();
    }

    void reset() {
        dut.rst = 1;
        dut.load_valid = dut.cmd_valid = dut.out_ready = 0;
        low();
        edge();
        edge();
        dut.rst = 0;
        low();
        cycles = enabled_rows = 0;
#ifdef TCU4_PROFILE
        phase.fill(0);
#endif
    }

    void run_frame(std::istream& commands, unsigned row, unsigned col, unsigned m, unsigned n,
                   std::vector<int32_t>& output) {
        std::array<std::vector<Beat>, 4> streams;
        for (unsigned lane = 0; lane < 4; ++lane) {
            unsigned count = read_word(commands);
            if (count > 4096) throw std::runtime_error("oversized stream");
            for (unsigned i = 0; i < count; ++i) {
                Beat beat{};
                beat.address = read_word(commands, 2);
                beat.bank = read_word(commands, 1);
                if (beat.address >= 1152 || beat.bank / 2 != lane / 2)
                    throw std::runtime_error("invalid SRAM destination");
                for (auto& word : beat.words) word = read_word(commands);
                streams[lane].push_back(beat);
            }
        }
        std::array<unsigned, 4> next{};
#ifdef TCU4_PROFILE
        uploading = true;
#endif
        for (unsigned round = 0; ; ++round) {
            bool done = true;
            dut.load_valid = 0;
            for (unsigned i = 0; i < 4; ++i) {
                if (next[i] == streams[i].size()) continue;
                done = false;
                // Deterministic gaps exercise the registered forwarding path.
                if ((round + i) % 17 == 5) continue;
                const Beat& beat = streams[i][next[i]];
                dut.load_valid |= 1 << i;
                dut.load_bank[i] = beat.bank;
                dut.load_addr[i] = beat.address;
                for (int w = 0; w < 4; ++w) dut.load_data[i][w] = beat.words[w];
            }
            low();
            if (done) break;
            if (dut.load_ready) {
                for (unsigned i = 0; i < 4; ++i) {
                    if (!(dut.load_valid & (1 << i))) continue;
                    scale_beats += streams[i][next[i]].address >= 1024 && dut.cmd_mode != 0;
                    ++next[i];
                    ++input_beats;
                }
            }
            if (round >= 14000) throw std::runtime_error("upload timeout");
            edge();
        }
#ifdef TCU4_PROFILE
        uploading = false;
#endif
        dut.cmd_valid = 1;
        low();
        for (unsigned wait = 0; !dut.cmd_ready; ++wait) {
            if (wait > 5) throw std::runtime_error("launch timeout");
            edge();
        }
        if (dut.cmd_error) throw std::runtime_error("invalid command");
        edge();
        dut.cmd_valid = 0;
        std::array<unsigned, 4> columns{};
        unsigned received = 0;
        for (unsigned round = 0; received != 64; ++round) {
            if (round > 12000) throw std::runtime_error("output timeout");
            dut.out_ready = 15 ^ (1 << (round % 4));
            low();
            for (unsigned i = 0; i < 4; ++i) {
                if (!((dut.out_ready & dut.out_valid) & (1 << i))) continue;
                if (columns[i] != dut.out_col[i] || columns[i] == 16)
                    throw std::runtime_error("unexpected output column");
                unsigned c = col + 16 * (i % 2) + columns[i]++;
                for (unsigned lane = 0; lane < 16; ++lane) {
                    unsigned r = row + 16 * (i / 2) + lane;
                    if (r < m && c < n) output[r * n + c] = int32_t(dut.out_data[i][lane]);
                }
                ++received;
                ++output_beats;
            }
            edge();
        }
        dut.out_ready = 0;
    }
};

int main(int argc, char** argv) {
    try {
        if (argc != 3) throw std::runtime_error("usage: simulate COMMANDS OUTPUT_I32");
        std::ifstream commands(argv[1], std::ios::binary);
        if (!commands || read_word(commands) != 0x344d5856)
            throw std::runtime_error("invalid VXM4 header");
        unsigned m = read_word(commands), n = read_word(commands);
        unsigned k = read_word(commands), padded_k = read_word(commands);
        unsigned mode = read_word(commands), block = read_word(commands);
        int32_t base = int32_t(read_word(commands));
        unsigned frames = read_word(commands);
        if (!m || m > 4096 || !n || n > 4096 || !k || padded_k < k || padded_k > 2048 ||
            (mode != 1 && mode != 2) || block != 16 || padded_k % 16 != 0 || base < -512 || base > 511 ||
            frames != ((m + 31) / 32) * ((n + 31) / 32))
            throw std::runtime_error("invalid VXM4 dimensions");
        Simulation sim;
        sim.reset();
        sim.dut.cmd_k = padded_k;
        sim.dut.cmd_mode = mode;
        sim.dut.cmd_block32 = block == 32;
        sim.dut.cmd_base = static_cast<uint32_t>(base) & 1023;
        std::vector<int32_t> output(m * n);
        for (unsigned row = 0; row < m; row += 32)
            for (unsigned col = 0; col < n; col += 32)
                sim.run_frame(commands, row, col, m, n, output);
        for (unsigned i = 0; i < output.size(); ++i) {
            auto expected = int32_t(read_word(commands));
            if (output[i] != expected)
                throw std::runtime_error("RTL mismatch at element " + std::to_string(i) +
                    ": expected " + std::to_string(expected) + ", observed " + std::to_string(output[i]));
        }
        if (commands.peek() != EOF || sim.forwarded != sim.input_beats)
            throw std::runtime_error("invalid stream length or multicast count");
        std::ofstream result(argv[2], std::ios::binary);
        for (uint32_t value : output) {
            for (unsigned i = 0; i < 4; ++i) result.put(char(value >> (8 * i)));
        }
        if (!result) throw std::runtime_error("failed to save output");
        std::cout << "{\"cycles\":" << sim.cycles << ",\"core_issue_cycles\":" << sim.core_issue_cycles
                  << ",\"enabled_row_cycles\":" << sim.enabled_rows << ",\"dma_read_bytes\":" << sim.input_beats * 16
                  << ",\"multicast_bytes\":" << sim.forwarded * 16 << ",\"dma_write_bytes\":" << sim.output_beats * 64
                  << ",\"scale_bytes\":" << sim.scale_beats * 16 << ",\"base\":" << base
                  << ",\"frames\":" << frames << ",\"padded_k\":" << padded_k
                  << ",\"compared_outputs\":" << output.size();
#ifdef TCU4_PROFILE
        std::cout << ",\"compute_active\":" << sim.phase[0] << ",\"dma_load_stall\":" << sim.phase[1]
                  << ",\"drain_stall\":" << sim.phase[2] << ",\"ctrl_overhead\":" << sim.phase[3];
#endif
        std::cout << "}\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
