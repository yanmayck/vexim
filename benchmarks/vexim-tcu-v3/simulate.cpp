#include "Vvexim_tcu_v3.h"
#include "verilated.h"

#include <algorithm>
#include <array>
#include <cfenv>
#include <cmath>
#include <cstdint>
#include <deque>
#include <fstream>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

using Beat = std::array<uint8_t, 16>;

class Reader {
    std::ifstream file;
public:
    explicit Reader(const char *path) : file(path, std::ios::binary) {
        if (!file) throw std::runtime_error("cannot open program");
    }
    void read(void *dst, size_t size) {
        if (!file.read(static_cast<char *>(dst), size))
            throw std::runtime_error("truncated program");
    }
    uint32_t word() {
        std::array<uint8_t, 4> bytes{};
        read(bytes.data(), bytes.size());
        return bytes[0] | uint32_t(bytes[1]) << 8 | uint32_t(bytes[2]) << 16 | uint32_t(bytes[3]) << 24;
    }
    uint32_t bounded(uint32_t lo, uint32_t hi) {
        const uint32_t value = word();
        if (value < lo || value > hi) throw std::runtime_error("invalid program field");
        return value;
    }
    void end() {
        if (file.peek() != std::char_traits<char>::eof()) throw std::runtime_error("trailing program data");
    }
};

struct Tensor {
    uint32_t addr, rows, cols;
    size_t stride() const { return (cols + 31) / 32 * 32; }
    size_t word(size_t row, size_t col) const { return addr + (row / 16) * stride() + col; }
    int get(const std::vector<Beat> &memory, size_t row, size_t col) const {
        return int8_t(memory.at(word(row, col))[row % 16]);
    }
    void set(std::vector<Beat> &memory, size_t row, size_t col, int bits) const {
        memory.at(word(row, col))[row % 16] = uint8_t(bits);
    }
};

static Tensor tensor(Reader &program, size_t size) {
    Tensor t{program.word(), program.bounded(1, 4096), program.bounded(1, 4096)};
    if (t.word(t.rows - 1, t.cols - 1) >= size) throw std::runtime_error("tensor exceeds DMA image");
    return t;
}

static int quant(double x) {
    return int(std::clamp(std::nearbyint(x), -128.0, 127.0));
}

struct Measurements {
    uint64_t cycles = 0, mac_steps = 0, overlap = 0, reads = 0, forwarded = 0, writes = 0;
    uint64_t logical_ops = 0, physical_ops = 0, replicated_reads = 0, host_stages = 0;
};

static void tick(Vvexim_tcu_v3 &dut) {
    dut.clk = 1;
    dut.eval();
    dut.clk = 0;
    dut.eval();
}

static void linear(Reader &program, std::vector<Beat> &memory, Vvexim_tcu_v3 &dut, Measurements &total) {
    const uint32_t useful_k = program.bounded(1, 4096);
    const uint32_t k = program.bounded(4, 4096);
    const uint32_t m = program.bounded(1, 4096), n = program.bounded(1, 4096);
    const bool sparse = program.bounded(0, 1);
    const uint32_t activation = program.bounded(0, 2);
    const uint32_t shift = program.bounded(0, 31);
    const uint32_t count = program.bounded(1, 16384);
    if (k != (useful_k + 3) / 4 * 4 || count != ((m+31)/32)*((n+31)/32))
        throw std::runtime_error("frame count or K disagrees with tensor shape");
    std::vector<std::array<uint32_t, 8>> frames(count);
    const uint32_t wbeats = 4 + (sparse ? k / 4 * 3 : k);
    for (auto &frame : frames) {
        for (size_t i = 0; i < frame.size(); ++i) {
            frame[i] = program.word();
            const size_t beats = i < 2 ? k : i < 4 ? wbeats : 16;
            if (frame[i] >= memory.size() || beats > memory.size() - frame[i])
                throw std::runtime_error("command exceeds DMA image");
        }
    }

    struct Response { uint32_t addr; uint64_t eligible; };
    std::array<std::deque<Response>, 4> responses;
    uint64_t cycles = 0, mac = 0, overlap = 0, reads = 0, forwarded = 0, writes = 0;
    uint32_t issuing = 0, finished = 0;
    dut.cmd_k = k;
    dut.cmd_sparse = sparse;
    dut.cmd_activation = activation;
    dut.cmd_shift = shift;
    while (finished < count) {
        if (++cycles > uint64_t(count)*(8*k+256))
            throw std::runtime_error("DMA/NoC timed out");
        dut.cmd_valid = issuing < count;
        if (dut.cmd_valid) {
            const auto &frame = frames[issuing];
            for (size_t i = 0; i < 2; ++i) { dut.cmd_a[i] = frame[i]; dut.cmd_b[i] = frame[2+i]; }
            for (size_t i = 0; i < 4; ++i) dut.cmd_c[i] = frame[4+i];
        }
        dut.rd_ready = 0;
        dut.wr_ready = 0;
        dut.rsp_valid = 0;
        for (size_t p = 0; p < 4; ++p) {
            const unsigned bit = 1u << p;
            if ((cycles + 2*p) % 13 != 0) dut.rd_ready |= bit;
            if ((cycles + p) % 9 != 0) dut.wr_ready |= bit;
            if (!responses[p].empty() && responses[p].front().eligible <= cycles) {
                dut.rsp_valid |= bit;
                const Beat &beat = memory.at(responses[p].front().addr);
                for (size_t w = 0; w < 4; ++w) {
                    dut.rsp_data[p][w] = beat[4*w] | uint32_t(beat[4*w+1]) << 8 |
                        uint32_t(beat[4*w+2]) << 16 | uint32_t(beat[4*w+3]) << 24;
                }
            }
        }

        dut.eval();
        if (dut.cmd_error) throw std::runtime_error("descriptor rejected by hardware");
        issuing += dut.cmd_valid && dut.cmd_ready;
        mac += dut.mac_issue;
        overlap += dut.prefetch_issue;
        for (size_t p = 0; p < 4; ++p) {
            const unsigned bit = 1u << p;
            forwarded += (dut.noc_delivered & bit) != 0;
            if (dut.rsp_valid & dut.rsp_ready & bit) responses[p].pop_front();
            if (dut.rd_valid & dut.rd_ready & bit) {
                responses[p].push_back({dut.rd_addr[p], cycles+3+(reads%3)});
                ++reads;
            }
            if (dut.wr_valid & dut.wr_ready & bit) {
                Beat &beat = memory.at(dut.wr_addr[p]);
                for (size_t byte = 0; byte < beat.size(); ++byte)
                    beat[byte] = uint8_t(dut.wr_data[p][byte/4] >> ((byte%4)*8));
                ++writes;
            }
        }
        tick(dut);
        finished += dut.done;
    }
    const uint64_t expected_mac = uint64_t(count) * (sparse ? k / 2 : k);
    if (mac != expected_mac || reads != uint64_t(count)*2*(k+wbeats) ||
        writes != uint64_t(count)*64 || forwarded != reads)
        throw std::runtime_error("hardware event accounting disagrees with compiled schedule");
    const uint64_t logical_ops = uint64_t(2)*m*n*useful_k;
    total.cycles += cycles;
    total.mac_steps += mac;
    total.overlap += overlap;
    total.reads += reads;
    total.forwarded += forwarded;
    total.replicated_reads += reads + forwarded;
    total.writes += writes;
    total.logical_ops += logical_ops;
    total.physical_ops += mac*2048;
    std::cout << "LINEAR " << m << ' ' << n << ' ' << useful_k << ' ' << sparse << ' '
              << count << ' ' << cycles << ' ' << mac << ' ' << overlap << ' ' << reads << ' ' << forwarded << ' '
              << writes << '\n';
}

static bool same(const Tensor &a, const Tensor &b) {
    return a.rows == b.rows && a.cols == b.cols;
}

static void attention(Reader &program, std::vector<Beat> &memory) {
    const uint32_t heads = program.bounded(1, 128);
    const Tensor q = tensor(program, memory.size()), k = tensor(program, memory.size());
    const Tensor v = tensor(program, memory.size()), out = tensor(program, memory.size());
    if (!same(q,k) || !same(q,v) || !same(q,out) || q.cols % heads || q.rows > 512)
        throw std::runtime_error("invalid attention shape");
    const size_t lanes = q.cols / heads;
    const double scale = 1.0 / (256.0 * std::sqrt(double(lanes)));
    std::vector<double> scores(q.rows);
    for (size_t row = 0; row < q.rows; ++row) {
        for (size_t head = 0; head < heads; ++head) {
            const size_t first = head*lanes, end = first+lanes;
            double max = -std::numeric_limits<double>::infinity();
            for (size_t token = 0; token <= row; ++token) {
                int dot = 0;
                for (size_t c = first; c < end; ++c) dot += q.get(memory,row,c)*k.get(memory,token,c);
                scores[token] = dot * scale;
                max = std::max(max,scores[token]);
            }
            double denominator = 0;
            for (size_t token = 0; token <= row; ++token) {
                scores[token] = std::exp(scores[token]-max);
                denominator += scores[token];
            }
            for (size_t c = first; c < end; ++c) {
                double numerator = 0;
                for (size_t token = 0; token <= row; ++token) numerator += scores[token]*v.get(memory,token,c);
                out.set(memory,row,c,quant(numerator/denominator));
            }
        }
    }
}

static void normalize(Reader &program, std::vector<Beat> &memory) {
    const Tensor src = tensor(program, memory.size()), out = tensor(program, memory.size());
    if (!same(src, out)) throw std::runtime_error("invalid LayerNorm shape");
    for (size_t row = 0; row < src.rows; ++row) {
        double mean = 0;
        for (size_t c = 0; c < src.cols; ++c) mean += src.get(memory,row,c);
        mean /= src.cols;
        double var = 0;
        for (size_t c = 0; c < src.cols; ++c) {
            const double diff = src.get(memory,row,c)-mean;
            var += diff*diff;
        }
        const double denominator = std::sqrt(var/src.cols+0.00256);
        for (size_t c = 0; c < src.cols; ++c)
            out.set(memory,row,c,quant(16.0*(src.get(memory,row,c)-mean)/denominator));
    }
}

static void residual(Reader &program, std::vector<Beat> &memory) {
    const Tensor a = tensor(program, memory.size()), b = tensor(program, memory.size());
    const Tensor out = tensor(program, memory.size());
    if (!same(a,b) || !same(a,out)) throw std::runtime_error("invalid residual shape");
    for (size_t r = 0; r < a.rows; ++r)
        for (size_t c = 0; c < a.cols; ++c)
            out.set(memory,r,c,std::clamp(a.get(memory,r,c)+b.get(memory,r,c),-128,127));
}

static uint64_t check(Reader &program, const std::vector<Beat> &memory, uint32_t count, const char *csv) {
    std::ofstream output(csv);
    if (!output) throw std::runtime_error("cannot open output CSV");
    output << "tensor,row,column,int8\n";
    uint64_t verified = 0;
    while (count--) {
        const Tensor t = tensor(program, memory.size());
        const bool publish = program.bounded(0,1);
        std::string name(program.bounded(1,256),'\0');
        program.read(name.data(),name.size());
        if (name.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-") != std::string::npos)
            throw std::runtime_error("invalid tensor name");
        for (size_t r = 0; r < t.rows; ++r) {
            for (size_t c = 0; c < t.cols; ++c) {
                uint8_t raw;
                program.read(&raw,1);
                const int value = t.get(memory,r,c);
                if (value != int8_t(raw))
                    throw std::runtime_error("mismatch at " + name + "[" + std::to_string(r) + "," +
                                             std::to_string(c) + "]: " + std::to_string(value) + " vs " +
                                             std::to_string(int8_t(raw)));
                if (publish) output << name << ',' << r << ',' << c << ',' << value << '\n';
                ++verified;
            }
        }
    }
    if (!output) throw std::runtime_error("inference CSV write failed");
    return verified;
}

int main(int argc, char **argv) {
    try {
        if (argc != 3) throw std::runtime_error("usage: Vvexim_tcu_v3 PROGRAM.vxn OUTPUT.csv");
        std::fesetround(FE_TONEAREST);
        Reader program(argv[1]);
        char magic[4];
        program.read(magic,4);
        if (std::string(magic,4) != "VXN3" || program.word() != 1)
            throw std::runtime_error("unsupported program format");
        std::vector<Beat> memory(program.bounded(1,1<<24));
        const uint32_t stages = program.bounded(1,65536), checks = program.bounded(1,65536);
        for (Beat &beat : memory) program.read(beat.data(),beat.size());

        Vvexim_tcu_v3 dut;
        dut.rst = 1;
        dut.cmd_valid = 0;
        dut.rsp_valid = 0;
        dut.rd_ready = 0;
        dut.wr_ready = 0;
        tick(dut);
        dut.rst = 0;
        Measurements stats;
        for (uint32_t stage = 0; stage < stages; ++stage) {
            switch (program.bounded(0,3)) {
                case 0: linear(program,memory,dut,stats); continue;
                case 1: attention(program,memory); break;
                case 2: normalize(program,memory); break;
                case 3: residual(program,memory); break;
            }
            ++stats.host_stages;
        }
        const uint64_t verified = check(program,memory,checks,argv[2]);
        program.end();
        std::cout << "TOTAL " << stats.cycles << ' ' << stats.mac_steps << ' ' << stats.overlap << ' '
                  << 16*stats.reads << ' ' << 16*stats.forwarded << ' ' << 16*stats.replicated_reads << ' '
                  << 16*stats.writes << ' '
                  << stats.logical_ops << ' ' << stats.physical_ops << ' ' << stats.host_stages << ' '
                  << verified << "\nPASS\n";
        dut.final();
    } catch (const std::exception &err) {
        std::cerr << err.what() << '\n';
        return 1;
    }
}
