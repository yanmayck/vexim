"""Emit the PE, array, SRAM, epilogue and flattened controller as Vexim."""
from pathlib import Path
import argparse

N = 16
DEPTH = 1024


class Module:
    def __init__(self, name):
        self.lines = [f"module {name}"]
        self.number = 0
        self.constants = {}

    def port(self, kind, name, width):
        self.lines.append(f"{kind} {name} u{width}")
        return name

    def input(self, name, width):
        return self.port("input", name, width)

    def wire(self, width, name=None):
        if name is None:
            self.number += 1
            name = f"t{self.number}"
        return self.port("wire", name, width)

    def op(self, width, operator, *args, dest=None):
        dest = dest or self.wire(width)
        self.lines.append(f"comb {dest} {operator} " + " ".join(map(str, args)))
        return dest

    def const(self, width, value):
        key = (width, value)
        if key not in self.constants:
            self.constants[key] = self.op(width, "const", value % (1 << width))
        return self.constants[key]

    def mux(self, width, sel, yes, no):
        return self.op(width, "mux", sel, yes, no)

    def bits(self, value, high, low):
        return self.op(high - low + 1, "slice", value, high, low)

    def cat(self, aw, a, bw, b):
        return self.op(aw + bw, "concat", a, b)

    def invert(self, flag):
        return self.op(1, "xor", flag, self.const(1, 1))

    def conjunction(self, *flags):
        a, *rest = flags
        for b in rest:
            a = self.op(1, "and", a, b)
        return a

    def disjunction(self, *flags):
        a, *rest = flags
        for b in rest:
            a = self.op(1, "or", a, b)
        return a

    def eq(self, width, value, k):
        return self.op(1, "eq", value, self.const(width, k))

    def delay(self, width, data, dest=None):
        dest = dest or self.wire(width)
        self.lines.append(f"sync {dest} clk rst {data}")
        return dest

    def hold(self, width, dest, enable, data):
        return self.delay(width, self.mux(width, enable, data, dest), dest)

    def output(self, name, width, value):
        self.port("output", name, width)
        self.op(width, "copy", value, dest=name)

    def inc(self, width, x):
        return self.op(width, "add", x, self.const(width, 1))

    def signed(self, src, width, result):
        pad = self.mux(result-width, self.bits(src, width-1, width-1),
                       self.const(result-width, -1), self.const(result-width, 0))
        return self.cat(result-width, pad, width, src)

    def pack(self, parts, width):
        result = parts[-1]
        used = width
        for part in reversed(parts[:-1]):
            result = self.cat(used, result, width, part)
            used += width
        return result

    def mem(self, name, width, count, rd, wr, addr, value):
        self.lines.append(f"mem {name} u{width} {count}")
        out = self.wire(width)
        self.lines.append(f"read_sync {out} {name} clk {rd}")
        self.lines.append(f"write {name} clk {wr} {addr} {value}")
        return out

    def write(self, folder, name):
        (folder / f"{name}.vex").write_text("\n".join(self.lines + ["end", ""]))


def clocked(name):
    module = Module(name)
    module.input("clk", 1)
    module.input("rst", 1)
    return module


def pe(m, activation, total, weight, hard, acc_width=20):
    forwarded = m.delay(8, activation)
    if hard:
        product = m.op(16, "mul", m.signed(activation, 8, 16), m.signed(weight, 8, 16))
        product = m.delay(16, m.delay(16, m.delay(16, product)))
    else:
        # Two pipelined four-term halves. The high sign bit has negative weight.
        a_inv = m.op(9, "sub", m.const(9, 0), m.signed(activation, 8, 9))
        terms = []
        for i in range(8):
            if i == 7:
                value = m.cat(9, a_inv, 7, m.const(7, 0))
            elif i:
                value = m.cat(16-i, m.signed(activation, 8, 16-i), i, m.const(i, 0))
            else:
                value = m.signed(activation, 8, 16)
            terms.append(m.mux(16, m.bits(weight, i, i), value, m.const(16, 0)))
        halves = []
        for i in (0, 4):
            p = m.delay(16, m.op(16, "add", terms[i], terms[i+1]))
            q = m.delay(16, m.op(16, "add", terms[i+2], terms[i+3]))
            halves.append(m.delay(16, m.op(16, "add", p, q)))
        product = m.delay(16, m.op(16, "add", *halves))
    # A block has 16 products. Full INT32 accumulation across blocks is
    # performed at the output, so the vertical sum needs 20 signed bits.
    chained = m.delay(acc_width, m.op(acc_width, "add", total, m.signed(product, 16, acc_width)))
    return forwarded, chained


def array(m, act, wgt, weight_write, weight_row, hard_rows):
    above = [m.const(20, 0)] * N
    staged = [m.delay(8, value) for value in wgt]
    for r in range(N):
        a = act[r]
        for _ in range(r):
            a = m.delay(8, a)
        row_write = m.conjunction(weight_write, m.eq(4, weight_row, r))
        row_write = m.delay(1, row_write)
        for c in range(N):
            w = m.wire(8)
            m.hold(8, w, row_write, staged[c])
            a, above[c] = pe(m, a, above[c], w, r < hard_rows)
    return above


def sram(m, rd, wr, read_bank, write_bank, enable, weight, lo, hi):
    data = {}
    for is_weight, label in [(0, "act"), (1, "wgt")]:
        for bank in (0, 1):
            both = m.conjunction(enable, m.eq(1, weight, is_weight), m.eq(1, write_bank, bank))
            for i, link in enumerate((lo, hi)):
                data[is_weight, bank, i] = m.mem(f"{label}_bank_{bank}_{i}", 64, DEPTH, rd, both, wr, link)
    return [m.mux(64, read_bank, data[k, 1, i], data[k, 0, i])
            for k in (0, 1) for i in (0, 1)]


def epilogue(m, value, bias, scale, shift):
    biased = m.delay(32, m.op(32, "add", value, bias))
    relu = m.mux(32, m.bits(biased, 31, 31), m.const(32, 0), biased)
    # One shared signed INT8 scale, product held in signed INT40.
    negative = m.bits(scale, 7, 7)
    magnitude = m.mux(8, negative, m.op(8, "sub", m.const(8, 0), scale), scale)
    wide_scale = m.op(24, "zext", magnitude)
    partials = [m.delay(24, m.op(24, "mul", m.op(24, "zext", m.bits(relu, j+15, j)), wide_scale))
                for j in (0, 16)]
    aligned = m.cat(24, partials[1], 16, m.const(16, 0))
    unsigned = m.delay(40, m.op(40, "add", aligned, m.op(40, "zext", partials[0])))
    product = m.delay(40, m.mux(40, negative, m.op(40, "sub", m.const(40, 0), unsigned), unsigned))
    # Saturation to an INT8 result after a 6-bit arithmetic barrel shift.
    value = product
    for i in range(6):
        n = 1 << i
        fill = m.mux(n, m.bits(value, 39, 39), m.const(n, -1), m.const(n, 0))
        shifted = m.cat(n, fill, 40-n, m.bits(value, 39, n))
        value = m.mux(40, m.bits(shift, i, i), shifted, value)
        if i == 2:
            value = m.delay(40, value)
    upper = m.op(1, "sgt", value, m.const(40, 127))
    lower = m.op(1, "slt", value, m.const(40, -128))
    clipped = m.mux(8, upper, m.const(8, 127),
                    m.mux(8, lower, m.const(8, -128), m.bits(value, 7, 0)))
    return m.delay(8, clipped)


def counter64(m, name, clear, tick, increment=1):
    # Count at the acceptance boundary. Segment carries across a short
    # chain with early overflow predicates (avoids a 64-bit carry path).
    chunks = [m.wire(16) for _ in range(4)]
    carry = tick
    for i, reg in enumerate(chunks):
        stride = increment if i == 0 else 1
        value = m.op(16, "add", reg, m.const(16, stride))
        upd = m.mux(16, carry, value, reg)
        m.delay(16, m.mux(16, clear, m.const(16, 0), upd), reg)
        overflow = m.op(1, "ge", reg, m.const(16, 65536-stride))
        carry = m.conjunction(carry, overflow)
    m.output(name, 64, m.pack(chunks, 16))


def make_top(folder, hard_rows):
    m = clocked("vexim_tcu_top")
    ports = {"begin_job": 1, "load_cmd": 32, "sys_cmd": 32, "vec_cmd": 32, "store_cmd": 32,
             "config_valid": 1, "config_index": 4, "config_bias": 32,
             "dma_rd_ready": 1, "dma_rsp_valid": 1, "dma_rsp_lo": 64, "dma_rsp_hi": 64,
             "dma_wr_ready": 1}
    for name, width in ports.items():
        m.input(name, width)
    job = m.wire(1, "job_busy")
    new_job = m.conjunction("begin_job", m.invert(job))
    m.output("busy", 1, job)
    zero = m.const(1, 0)
    one = m.const(1, 1)
    # Four 32-bit command fields. Bit 0 is request valid for load/execute.
    # Load: [31:8] external beat address, [7:2] local tile slot, [1] local pair.
    # System: [3] job last, [2] final K block, [1] first K block,
    #         [4] local pair, [10:5] local tile slot. Fixed 16x16x16 blocks.
    # Vector: [7:0] signed multiplier, [13:8] shift.
    # Store: [31:1] external beat address.
    load = m.wire(1, "load_busy")
    comp = m.wire(1, "compute_busy")
    store = m.wire(1, "store_busy")
    ready_bank = [m.wire(1, f"ready_bank_{i}") for i in range(2)]
    load_bank = m.wire(1, "loading_bank")
    active_bank = m.wire(1, "active_bank")
    input_bank = m.bits("load_cmd", 1, 1)
    command_bank = m.bits("sys_cmd", 4, 4)
    free_input = m.invert(m.mux(1, input_bank, *reversed(ready_bank)))
    different_bank = m.op(1, "ne", input_bank, active_bank)
    load_ready = m.conjunction(job, m.invert(load), free_input,
                               m.disjunction(m.invert(comp), different_bank))
    load_fire = m.conjunction(load_ready, m.bits("load_cmd", 0, 0))
    m.output("load_ready", 1, load_ready)
    m.hold(1, load_bank, load_fire, input_bank)
    loaded = m.wire(6, "loaded_beats")
    requested = m.wire(6, "requested_beats")
    src = m.wire(24, "dma_source")
    load_slot = m.wire(6, "load_slot")
    active_slot = m.wire(6, "active_slot")
    m.hold(6, load_slot, load_fire, m.bits("load_cmd", 7, 2))
    need_req = m.op(1, "lt", requested, m.const(6, 32))
    rdvalid = m.conjunction(load, need_req)
    req_fire = m.conjunction(rdvalid, "dma_rd_ready")
    outstanding = m.op(1, "lt", loaded, requested)
    rspready = m.conjunction(load, outstanding)
    recv = m.conjunction(rspready, "dma_rsp_valid")
    load_done = m.conjunction(recv, m.eq(6, loaded, 31))
    m.output("dma_rd_valid", 1, rdvalid)
    m.output("dma_rd_address", 24, src)
    m.output("dma_rsp_ready", 1, rspready)
    m.delay(24, m.mux(24, load_fire, m.bits("load_cmd", 31, 8),
                        m.mux(24, req_fire, m.inc(24, src), src)), src)
    for reg, event in ((loaded, recv), (requested, req_fire)):
        nxt = m.mux(6, event, m.inc(6, reg), reg)
        m.delay(6, m.mux(6, load_fire, m.const(6, 0), nxt), reg)
    m.delay(1, m.mux(1, load_fire, one, m.conjunction(load, m.invert(load_done))), load)

    first = m.wire(1, "first_k")
    final = m.wire(1, "final_k")
    job_last = m.wire(1, "job_last")
    store_last = m.wire(1, "store_last")
    can_buffer = m.disjunction(m.invert(m.bits("sys_cmd", 2, 2)), m.invert(store))
    sys_ready = m.conjunction(job, m.invert(comp), can_buffer,
                              m.mux(1, command_bank, *reversed(ready_bank)))
    start = m.conjunction(sys_ready, m.bits("sys_cmd", 0, 0))
    m.output("sys_ready", 1, sys_ready)
    m.hold(6, active_slot, start, m.bits("sys_cmd", 10, 5))
    for name, idx in ((first, 1), (final, 2), (job_last, 3), (active_bank, 4)):
        m.hold(1, name, start, m.bits("sys_cmd", idx, idx))
    for i, ready in enumerate(ready_bank):
        set_flag = m.conjunction(load_done, m.eq(1, load_bank, i))
        clear_flag = m.conjunction(start, m.eq(1, command_bank, i))
        m.delay(1, m.disjunction(set_flag, m.conjunction(ready, m.invert(clear_flag))), ready)

    phase = m.wire(7, "phase")
    # Each job tile uses a fixed schedule: 16 weight reads, two clocks to
    # install the final row, then 16 activation reads and wave/epilogue drain.
    phase_end = m.eq(7, phase, 77)
    comp_done = m.conjunction(comp, phase_end)
    m.delay(1, m.disjunction(start, m.conjunction(comp, m.invert(comp_done))), comp)
    m.delay(7, m.mux(7, start, m.const(7, 0),
                       m.mux(7, comp, m.inc(7, phase), phase)), phase)
    weight_start = m.conjunction(comp, m.op(1, "lt", phase, m.const(7, 16)))
    act_start = m.conjunction(comp, m.op(1, "ge", phase, m.const(7, 18)),
                              m.op(1, "lt", phase, m.const(7, 34)))
    rd_low = m.bits(phase, 3, 0)
    read_addr = m.cat(6, active_slot, 4, rd_low)
    write_addr = m.cat(6, load_slot, 4, m.bits(loaded, 3, 0))
    a0, a1, w0, w1 = sram(m, read_addr, write_addr, active_bank, load_bank, recv,
                          m.bits(loaded, 4, 4), "dma_rsp_lo", "dma_rsp_hi")
    lanes = lambda lo, hi: [m.bits(word, i*8+7, i*8) for word in (lo, hi) for i in range(8)]
    raw_a = lanes(a0, a1)
    av = m.delay(1, act_start)
    a = [m.mux(8, av, x, m.const(8, 0)) for x in raw_a]
    wv = m.delay(1, weight_start)
    row = m.delay(4, rd_low)
    sums = array(m, a, lanes(w0, w1), wv, row, hard_rows)
    scale = m.wire(8, "scale")
    shift = m.wire(6, "shift")
    m.hold(8, scale, start, m.bits("vec_cmd", 7, 0))
    m.hold(6, shift, start, m.bits("vec_cmd", 13, 8))
    tagged = m.delay(4, rd_low)
    valids, tags = [av], [tagged]
    for _ in range(34):
        valids.append(m.delay(1, valids[-1]))
        tags.append(m.delay(4, tags[-1]))

    output_cmd = m.wire(31, "stored_command")
    m.hold(31, output_cmd, start, m.bits("store_cmd", 31, 1))
    initiate_store = m.conjunction(comp_done, final)
    m.hold(1, store_last, initiate_store, job_last)
    store_position = m.wire(4, "store_position")
    store_address = m.wire(31, "store_address")
    put = m.conjunction(store, "dma_wr_ready")
    last = m.conjunction(put, m.eq(4, store_position, 15))
    finished = m.conjunction(last, store_last)
    m.delay(1, m.disjunction(new_job, m.conjunction(job, m.invert(finished))), job)
    m.output("done", 1, m.delay(1, finished))
    m.delay(1, m.disjunction(initiate_store, m.conjunction(store, m.invert(last))), store)
    rd_pos = m.mux(4, initiate_store, m.const(4, 0),
                   m.mux(4, put, m.inc(4, store_position), store_position))
    m.delay(4, rd_pos, store_position)
    m.delay(31, m.mux(31, initiate_store, output_cmd,
                      m.mux(31, put, m.inc(31, store_address), store_address)), store_address)
    m.output("dma_wr_valid", 1, store)
    m.output("dma_wr_address", 31, store_address)

    groups = []
    for c, block in enumerate(sums):
        # Row tag follows the three product stages, one sum stage and the
        # Manhattan distance from the array's upper left to this output.
        offset = N-1+c+4
        active = valids[offset]
        row_addr = tags[offset]
        nxt_out = m.wire(32)
        prior = m.mem(f"psum_{c}", 32, 16, tags[offset-1], active, row_addr, nxt_out)
        m.op(32, "add", m.signed(block, 20, 32), m.mux(32, first, m.const(32, 0), prior),
             dest=nxt_out)
        bias = m.wire(32)
        m.hold(32, bias, m.conjunction("config_valid", m.eq(4, "config_index", c)), "config_bias")
        # Pipeline the intertile addition before entering the epilogue.
        result = epilogue(m, m.delay(32, nxt_out), bias, scale, shift)
        wr = m.conjunction(active, final)
        addr = row_addr
        for _ in range(7):
            wr = m.delay(1, wr)
            addr = m.delay(4, addr)
        groups.append(m.mem(f"output_{c}", 8, 16, rd_pos, wr, addr, result))
    for half in range(2):
        m.output(("dma_wr_lo", "dma_wr_hi")[half], 64, m.pack(groups[8*half:8*half+8], 8))

    active_wave = m.conjunction(comp, m.op(1, "ge", phase, m.const(7, 19)),
                                m.op(1, "lt", phase, m.const(7, 65)))
    counter64(m, "pmu_total_cycles", new_job, job)
    counter64(m, "pmu_mac_active_cycles", new_job, active_wave)
    counter64(m, "pmu_dma_read_bytes", new_job, recv, 16)
    counter64(m, "pmu_dma_write_bytes", new_job, put, 16)
    m.write(folder, "vexim_tcu_top")


def standalone(folder, hard_rows):
    m = clocked("vexim_pe")
    a = m.input("act_in", 8)
    b = m.input("weight_reg", 8)
    total = m.input("acc_in", 32)
    act, acc = pe(m, a, total, b, True, acc_width=32)
    m.output("act_out", 8, act)
    m.output("acc_out", 32, acc)
    m.write(folder, "vexim_pe")

    m = clocked("vexim_systolic_16x16")
    a = [m.input(f"a{i}", 8) for i in range(N)]
    w = [m.input(f"w{i}", 8) for i in range(N)]
    we, row = m.input("load", 1), m.input("row", 4)
    for c, value in enumerate(array(m, a, w, we, row, hard_rows)):
        m.output(f"sum{c}", 32, m.signed(value, 20, 32))
    m.write(folder, "vexim_systolic_16x16")

    m = clocked("vexim_pingpong_sram")
    ports = [m.input(n, w) for n, w in (("rd", 10), ("wr", 10), ("rd_bank", 1), ("wr_bank", 1),
                                     ("enable", 1), ("weight", 1), ("lo", 64), ("hi", 64))]
    for name, value in zip(("act_lo", "act_hi", "wgt_lo", "wgt_hi"), sram(m, *ports)):
        m.output(name, 64, value)
    m.write(folder, "vexim_pingpong_sram")

    m = clocked("vexim_epilogue")
    scale, shift = m.input("scale", 8), m.input("shift", 6)
    for i in range(N):
        x, bias = m.input(f"x{i}", 32), m.input(f"bias{i}", 32)
        m.output(f"result{i}", 8, epilogue(m, x, bias, scale, shift))
    m.write(folder, "vexim_epilogue")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--hard-rows", type=int, choices=range(8), default=7)
    args = p.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    make_top(args.output, args.hard_rows)
    standalone(args.output, args.hard_rows)


if __name__ == "__main__":
    main()
