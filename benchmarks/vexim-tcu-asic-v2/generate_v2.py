"""Generate the output-stationary Vexim design."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vexim-tcu-h100"))
from generate import clocked, counter64, epilogue

N = 16
DEPTH = 4096
TOP = "vexim_tcu_v2"


def generate(folder):
    m = clocked(TOP)
    ports = {
        "begin_job": 1, "config_bias": 32, "config_index": 4, "config_valid": 1,
        "config_scale": 8, "config_shift": 6,
        "panel_valid": 1, "panel_src": 24, "panel_dst": 24, "panel_k": 13,
        "panel_a_beats": 13, "panel_b_beats": 13, "panel_rows": 6, "panel_cols": 6,
        "panel_last": 1, "dma_rd_ready": 1, "dma_rsp_valid": 1, "dma_rsp_lo": 64,
        "dma_rsp_hi": 64, "dma_wr_ready": 1,
    }
    for name, width in ports.items():
        m.input(name, width)

    def reg(name, width=1):
        return m.wire(width, name)

    def zero(width):
        return m.const(width, 0)

    def add(width, a, b):
        return m.op(width, "add", a, b)

    def eq(a, b):
        return m.op(1, "eq", a, b)

    def flag(q, set_, clear):
        m.delay(1, m.disjunction(set_, m.conjunction(q, m.invert(clear))), q)

    def latch(width, name, enable, value):
        q = reg(name, width)
        m.hold(width, q, enable, value)
        return q

    busy = reg("job_busy")
    finished = reg("job_finished")
    new_job = m.conjunction("begin_job", m.invert(busy))
    flag(busy, new_job, finished)
    m.output("busy", 1, busy)
    m.output("done", 1, m.delay(1, finished))

    # Ordered descriptors. DMA owns one pair until it fills, compute owns
    # the other until it issues the last K of the last output tile.
    load = reg("loading")
    accepted_last = reg("accepted_last_panel")
    loaded = [reg(f"pair_ready_{i}") for i in range(2)]
    load_bank, bank = reg("load_bank"), reg("compute_bank")
    panel_active = reg("panel_active")
    free_pair = m.invert(m.mux(1, load_bank, loaded[1], loaded[0]))
    safe_pair = m.disjunction(m.invert(panel_active), m.op(1, "ne", bank, load_bank))
    a_nonzero = m.op(1, "ne", "panel_a_beats", zero(13))
    b_nonzero = m.op(1, "ne", "panel_b_beats", zero(13))
    def shape_matches(tiles, beats):
        expected = m.op(19, "mul", m.op(19, "zext", tiles), m.op(19, "zext", "panel_k"))
        return eq(expected, m.op(19, "zext", beats))

    valid_shape = m.conjunction(a_nonzero, b_nonzero,
        m.op(1, "le", "panel_a_beats", m.const(13, DEPTH)),
        m.op(1, "le", "panel_b_beats", m.const(13, DEPTH)),
        m.op(1, "ge", "panel_k", m.const(13, N)),
        m.op(1, "le", "panel_k", m.const(13, DEPTH)),
        shape_matches("panel_rows", "panel_a_beats"),
        shape_matches("panel_cols", "panel_b_beats"))
    panel_ready = m.conjunction(busy, m.invert(accepted_last), m.invert(load), free_pair, safe_pair)
    m.output("panel_error", 1, m.conjunction(panel_ready, "panel_valid", m.invert(valid_shape)))
    m.output("panel_ready", 1, panel_ready)
    accepted = m.conjunction(panel_ready, "panel_valid")
    incoming = m.conjunction(accepted, valid_shape)
    flag(accepted_last, m.conjunction(incoming, "panel_last"), new_job)
    src = reg("request_address", 24)
    rq = reg("requested", 14)
    rv = reg("received", 14)
    a_len = latch(13, "a_length", incoming, "panel_a_beats")
    length = latch(14, "load_length", incoming, add(14, m.op(14, "zext", "panel_a_beats"),
                                                         m.op(14, "zext", "panel_b_beats")))
    rd_valid = m.conjunction(load, m.op(1, "lt", rq, length))
    request = m.conjunction(rd_valid, "dma_rd_ready")
    rsp_ready = m.conjunction(load, m.op(1, "lt", rv, rq))
    response = m.conjunction(rsp_ready, "dma_rsp_valid")
    load_done = m.conjunction(response, eq(m.inc(14, rv), length))
    flag(load, incoming, load_done)
    m.delay(1, m.mux(1, new_job, zero(1), m.op(1, "xor", load_bank, load_done)), load_bank)
    m.delay(24, m.mux(24, incoming, "panel_src", m.mux(24, request, m.inc(24, src), src)), src)
    for count, event in ((rq, request), (rv, response)):
        m.delay(14, m.mux(14, incoming, zero(14), m.mux(14, event, m.inc(14, count), count)), count)
    m.output("dma_rd_valid", 1, rd_valid)
    m.output("dma_rd_address", 24, src)
    m.output("dma_rsp_ready", 1, rsp_ready)

    # Per-pair descriptor storage. Shapes and byte counts describe the same
    # packed panels. The host supplies rows*K and cols*K as beat counts.
    panel_start = m.conjunction(busy, m.invert(panel_active), m.mux(1, bank, loaded[1], loaded[0]))
    meta = {}
    for field, width in (("dst", 24), ("k", 13), ("rows", 6), ("cols", 6), ("last", 1)):
        fields = [latch(width, f"{field}_pair_{i}", m.conjunction(incoming, m.eq(1, load_bank, i)),
                        f"panel_{field}") for i in range(2)]
        meta[field] = m.mux(width, bank, fields[1], fields[0])
    for i, ready in enumerate(loaded):
        flag(ready, m.conjunction(load_done, m.eq(1, load_bank, i)),
             m.conjunction(panel_start, m.eq(1, bank, i)))

    pending = reg("output_pending")
    started = reg("tiles_started")
    k = reg("k_index", 13)
    row, col = reg("tile_row", 6), reg("tile_col", 6)
    a_base, b_base = reg("a_tile_base", 12), reg("b_tile_base", 12)
    a_addr, b_addr = reg("a_read_address", 12), reg("b_read_address", 12)
    dst = reg("tile_dst", 24)
    klimit = latch(13, "k_limit", panel_start, meta["k"])
    row_limit = latch(6, "tile_rows", panel_start, meta["rows"])
    col_limit = latch(6, "tile_cols", panel_start, meta["cols"])
    last_panel = latch(1, "last_panel", panel_start, meta["last"])
    last_tile = m.conjunction(eq(m.inc(6, row), row_limit), eq(m.inc(6, col), col_limit))
    last_col = eq(m.inc(6, col), col_limit)
    # Only the final K needs to reserve an output slot. The next tile
    # can compute while the previous snapshot is being quantized and written.
    end_k = eq(m.inc(13, k), klimit)
    issue = m.wire(1, "issue_read")
    m.op(1, "and", panel_active, m.invert(m.conjunction(end_k, pending)), dest=issue)
    first = m.conjunction(issue, m.eq(13, k, 0))
    last_k = m.conjunction(issue, end_k)
    panel_done = m.conjunction(last_k, last_tile)
    job_issued = m.conjunction(panel_done, last_panel)
    flag(started, job_issued, new_job)
    flag(panel_active, panel_start, panel_done)
    m.delay(1, m.mux(1, new_job, zero(1), m.op(1, "xor", bank, panel_done)), bank)
    m.delay(13, m.mux(13, last_k, zero(13), m.mux(13, issue, m.inc(13, k), k)), k)
    m.delay(6, m.mux(6, panel_start, zero(6), m.mux(6, last_k,
                         m.mux(6, last_col, zero(6), m.inc(6, col)), col)), col)
    next_row = m.conjunction(last_k, last_col)
    m.delay(6, m.mux(6, panel_start, zero(6), m.mux(6, next_row, m.inc(6, row), row)), row)
    stride = m.bits(klimit, 11, 0)
    for addr, base, step, next_base in (
        (a_addr, a_base, m.mux(12, last_col, add(12, a_base, stride), a_base), next_row),
        (b_addr, b_base, m.mux(12, last_col, zero(12), add(12, b_base, stride)), last_k),
    ):
        m.delay(12, m.mux(12, panel_start, zero(12), m.mux(12, next_base, step, base)), base)
        subsequent = m.mux(12, last_k, step, m.inc(12, addr))
        m.delay(12, m.mux(12, panel_start, zero(12), m.mux(12, issue, subsequent, addr)), addr)
    m.delay(24, m.mux(24, panel_start, meta["dst"],
                      m.mux(24, last_k, add(24, dst, m.const(24, N)), dst)), dst)

    # Four 64-KiB single-port banks (each split into two 64-bit words).
    # Capture each synchronous read locally before the pair-select mux.
    a_response = m.op(1, "lt", rv, m.op(14, "zext", a_len))
    b_offset = m.op(12, "sub", m.bits(rv, 11, 0), m.bits(a_len, 11, 0))
    delayed_bank = m.delay(1, m.delay(1, bank))
    operands = []
    for label, rd, wr, is_kind in (
        ("a", a_addr, m.bits(rv, 11, 0), a_response),
        ("b", b_addr, b_offset, m.invert(a_response)),
    ):
        pair = []
        for i in range(2):
            en = m.conjunction(response, m.eq(1, load_bank, i), is_kind)
            address = m.mux(12, en, wr, rd)
            words = [m.delay(64, m.mem(f"sram_{label}{i}_{half}", 64, DEPTH,
                                      address, en, address, f"dma_rsp_{half}"))
                     for half in ("lo", "hi")]
            pair.append(words)
        words = [m.mux(64, delayed_bank, right, left) for left, right in zip(*pair)]
        operands.append([m.delay(8, m.bits(word, j*8+7, j*8)) for word in words for j in range(8)])

    # Registered broadcast along rows/columns. Each PE receives one (A,B)
    # pair every issue clock and keeps its own signed INT32 accumulator.
    stages = 6  # SRAM, bank register, mux, local broadcast, multiply x2.
    valids = []
    for signal in (issue, first, last_k):
        for _ in range(stages):
            signal = m.delay(1, signal)
        valids.append(signal)
    mac_valid, mac_first, mac_last = valids
    result = []
    for i, a in enumerate(operands[0]):
        result.append([])
        for j, b in enumerate(operands[1]):
            av = m.signed(m.delay(8, a), 8, 16)
            bv = m.signed(m.delay(8, b), 8, 16)
            product = m.delay(16, m.delay(16, m.op(16, "mul", av, bv)))
            acc = reg(f"acc_{i}_{j}", 32)
            accum = add(32, m.mux(32, mac_first, zero(32), acc), m.signed(product, 16, 32))
            m.hold(32, acc, mac_valid, accum)
            result[i].append(latch(32, f"result_{i}_{j}", mac_last, accum))

    # Save quantization configuration once per job. Stagger group captures
    # for four distinct physical register banks, then fan out to four lanes.
    scale = latch(8, "job_scale", new_job, "config_scale")
    shift = latch(6, "job_shift", new_job, "config_shift")
    group_scale = []
    capture = new_job
    for group in range(4):
        capture = m.delay(1, capture)
        group_scale.append(latch(8, f"scale_group_{group}", capture, scale))

    write_last = reg("output_job_last")
    m.hold(1, write_last, last_k, job_issued)
    result_dst = latch(24, "result_dst", last_k, dst)
    write = reg("store_active")
    put = m.conjunction(write, "dma_wr_ready")
    wr_row = reg("store_row", 4)
    store_done = m.conjunction(put, m.eq(4, wr_row, N-1))
    flag(pending, last_k, store_done)
    m.op(1, "and", store_done, write_last, dest=finished)
    ep_row = reg("epilogue_row", 4)
    ep_run = reg("epilogue_active")
    ep_last = m.conjunction(ep_run, m.eq(4, ep_row, N-1))
    flag(ep_run, mac_last, ep_last)
    m.delay(4, m.mux(4, mac_last, zero(4), m.mux(4, ep_run, m.inc(4, ep_row), ep_row)), ep_row)
    ep_wr, ep_addr, initiate = ep_run, ep_row, ep_last
    # Two row-selection stages and six stages in the shared v1 epilogue.
    for _ in range(8):
        ep_wr, ep_addr, initiate = m.delay(1, ep_wr), m.delay(4, ep_addr), m.delay(1, initiate)
    flag(write, initiate, store_done)
    rd_row = m.mux(4, initiate, zero(4), m.mux(4, put, m.inc(4, wr_row), wr_row))
    m.delay(4, rd_row, wr_row)
    m.output("dma_wr_valid", 1, write)
    m.output("dma_wr_address", 24, add(24, result_dst, m.op(24, "zext", wr_row)))

    def pick4(values, select):
        low = m.bits(select, 0, 0)
        high = m.bits(select, 1, 1)
        return m.mux(32, high, m.mux(32, low, values[3], values[2]),
                              m.mux(32, low, values[1], values[0]))

    groups = []
    row_low = m.bits(ep_row, 1, 0)
    row_high = m.delay(2, m.bits(ep_row, 3, 2))
    for j in range(N):
        intermediate = [m.delay(32, pick4([result[i][j] for i in range(r, r+4)], row_low))
                        for r in range(0, N, 4)]
        value = m.delay(32, pick4(intermediate, row_high))
        bias = latch(32, f"bias_{j}", m.conjunction("config_valid", m.invert(busy),
                                                   m.eq(4, "config_index", j)), "config_bias")
        out = epilogue(m, value, bias, group_scale[j//4], shift)
        # Epilogue write and first store are adjacent. Prefetch the first store
        # cycle from row zero, which is already written at that point.
        groups.append(m.mem(f"output_{j}", 8, 16, rd_row, ep_wr, ep_addr, out))
    for i, half in enumerate(("lo", "hi")):
        m.output(f"dma_wr_{half}", 64, m.pack(groups[i*8:i*8+8], 8))

    blocked_input = m.conjunction(m.invert(panel_active), m.invert(panel_start), m.invert(started))
    blocked_output = m.conjunction(write, m.invert("dma_wr_ready"))
    # A compute clock takes priority even when DMA concurrently backpressures.
    quiet = m.conjunction(busy, m.invert(mac_valid))
    stall = m.conjunction(quiet, m.disjunction(blocked_input, blocked_output))
    counter64(m, "pmu_total_cycles", new_job, busy)
    counter64(m, "pmu_compute_cycles", new_job, mac_valid)
    counter64(m, "pmu_fill_drain_cycles", new_job, m.conjunction(quiet, m.invert(stall)))
    counter64(m, "pmu_stall_cycles", new_job, stall)
    counter64(m, "pmu_dma_read_bytes", new_job, response, 16)
    counter64(m, "pmu_dma_write_bytes", new_job, put, 16)
    m.output("mac_valid", 1, mac_valid)
    m.write(folder, TOP)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    generate(args.output)
