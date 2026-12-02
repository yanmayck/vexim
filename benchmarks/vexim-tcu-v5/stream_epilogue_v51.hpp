#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>

class StreamEpilogue {
    static constexpr unsigned lanes = 32, block = 16, packed_bytes = 9;
    using Block = std::array<float, block>;
    const unsigned rows_, cols_, row_blocks_;
    const int base_, up_base_;
    std::array<Block, lanes> fragment_{};
    std::vector<int32_t> up_;
    std::vector<uint8_t> packed_;
    uint64_t retired_blocks_ = 0;

    static int code(double value, double step) {
        return int(std::clamp(std::nearbyint(value / step), -7.0, 7.0));
    }

    static void pack(const Block& values, uint8_t* out) {
        double peak = 0;
        for (double value : values) peak = std::max(peak, std::abs(value));
        int exponent = 0;
        if (peak != 0) {
            const int upper = int(std::clamp(std::ceil(std::log2(peak / 7.0)), -127.0, 127.0));
            double best = INFINITY;
            for (int candidate = upper; candidate >= std::max(-127, upper - 2); --candidate) {
                const double step = std::ldexp(1.0, candidate);
                double error = 0;
                for (double value : values) {
                    const double residual = value - code(value, step) * step;
                    error += residual * residual;
                }
                if (error < best) {
                    best = error;
                    exponent = candidate;
                }
            }
        }
        const double step = std::ldexp(1.0, exponent);
        for (unsigned i = 0; i < block / 2; ++i)
            out[i] = (code(values[2 * i], step) & 15) | ((code(values[2 * i + 1], step) & 15) << 4);
        out[block / 2] = exponent + 127;
    }

public:
    StreamEpilogue(unsigned rows, unsigned cols, int base, const std::string& up_file, int up_base)
        : rows_(rows), cols_(cols), row_blocks_((cols + block - 1) / block), base_(base), up_base_(up_base),
          packed_(rows * row_blocks_ * packed_bytes) {
        if (up_file.empty()) return;
        std::ifstream source(up_file, std::ios::binary);
        up_.resize(rows_ * cols_);
        for (auto& value : up_) {
            uint32_t bits = 0;
            for (unsigned byte = 0; byte < 4; ++byte) {
                const int next = source.get();
                if (next == EOF) throw std::runtime_error("truncated Up tensor for streamed SwiGLU");
                bits |= uint32_t(next) << (8 * byte);
            }
            value = static_cast<int32_t>(bits);
        }
        if (source.peek() != EOF) throw std::runtime_error("unexpected Up tensor suffix");
    }

    template <typename Beat>
    void process(unsigned first_row, unsigned column, const Beat& beat) {
        const unsigned pos = column % block;
        const unsigned group = column / block;
        if (group >= row_blocks_) return;
        for (unsigned lane = 0; lane < lanes && first_row + lane < rows_; ++lane) {
            const unsigned row = first_row + lane;
            double value = 0;
            if (column < cols_) {
                value = std::ldexp(double(static_cast<int32_t>(beat[lane])), base_);
                if (!up_.empty()) {
                    const double exp_value = std::exp(-std::abs(value));
                    const double silu = value * (value >= 0 ? 1.0 : exp_value) / (1.0 + exp_value);
                    value = std::ldexp(double(up_[row * cols_ + column]), up_base_) * silu;
                }
                if (!std::isfinite(static_cast<float>(value)))
                    throw std::runtime_error("stream epilogue value cannot be packed as FP32");
            }
            fragment_[lane][pos] = static_cast<float>(value);
            if (pos == block - 1) {
                pack(fragment_[lane], &packed_[(row * row_blocks_ + group) * packed_bytes]);
                ++retired_blocks_;
            }
        }
    }

    uint64_t save(const std::string& path) const {
        if (retired_blocks_ != rows_ * row_blocks_) throw std::runtime_error("incomplete stream epilogue");
        std::ofstream output(path, std::ios::binary);
        output.write(reinterpret_cast<const char*>(packed_.data()), packed_.size());
        if (!output) throw std::runtime_error("failed to save streamed packed output");
        return retired_blocks_;
    }
};
