#pragma once

#include <array>
#include <cstdint>
#include <ostream>

struct TileActivity {
    std::array<uint64_t, 48> sram{};
    std::array<uint64_t, 32> rows{};
    std::array<uint64_t, 8> ingress{};
    std::array<uint64_t, 7> fold{};
    std::array<uint64_t, 4> accumulation{};
    uint64_t output = 0;
    uint64_t input_payload_transitions = 0;
    std::array<uint32_t, 32> previous_payload{};

    template <std::size_t N>
    static void add_edges(std::array<uint64_t, N>& counts, uint64_t enable_mask) {
        while (enable_mask) {
            const auto bit = __builtin_ctzll(enable_mask);
            ++counts[bit];
            enable_mask &= enable_mask - 1;
        }
    }

    template <typename Dut>
    void sample(const Dut& dut, unsigned accepted) {
        add_edges(sram, dut.bank_clock_mask);
        add_edges(rows, dut.row_clock_mask);
        add_edges(ingress, accepted);
        add_edges(fold, dut.fold_clock_mask);
        add_edges(accumulation, dut.accum_clock_mask);
        output += dut.output_clock_active;
        for (unsigned lane = 0; lane < 8; ++lane) {
            for (unsigned word = 0; word < 4; ++word) {
                auto& previous = previous_payload[4 * lane + word];
                const uint32_t current = dut.load_data[lane][word];
                input_payload_transitions += __builtin_popcount(previous ^ current);
                previous = current;
            }
        }
    }

    template <std::size_t N>
    static void array(std::ostream& stream, const std::array<uint64_t, N>& counts) {
        stream << '[';
        for (std::size_t i = 0; i < N; ++i) {
            if (i) stream << ',';
            stream << counts[i];
        }
        stream << ']';
    }

    void write_json(std::ostream& stream, uint64_t cycles) const {
        stream << "{\"cycles\":" << cycles << ",\"sram\":";
        array(stream, sram);
        stream << ",\"rows\":";
        array(stream, rows);
        stream << ",\"ingress\":";
        array(stream, ingress);
        stream << ",\"fold\":";
        array(stream, fold);
        stream << ",\"accumulation\":";
        array(stream, accumulation);
        stream << ",\"output\":" << output
               << ",\"input_payload_transitions\":" << input_payload_transitions << '}';
    }
};
