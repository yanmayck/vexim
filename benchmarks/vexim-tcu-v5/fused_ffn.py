"""Compare a resident L2 SwiGLU schedule with its LPDDR spill equivalent."""

from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np


BLOCK = 16
MEMORY_BYTES_PER_CYCLE = 32
EPILOGUE_LANES = 32
STAGES = ("up", "gate", "down")
PMU = ("compute_active", "dma_load_stall", "drain_stall", "ctrl_overhead")
RTL_COUNTERS = (*PMU, "logical_dense_ops", "dma_read_bytes", "dma_write_bytes", "scale_bytes",
                "compared_outputs", "dma_compute_overlap_cycles", "drain_compute_overlap_cycles")


def ceil_div(value, divisor):
    return (value + divisor - 1) // divisor


def pack(compiler, directory, name, array):
    src, dst = (directory / f"{name}.{suffix}" for suffix in ("f32", "int4-e8m0"))
    np.asarray(array, dtype="<f4").tofile(src)
    subprocess.run([compiler, "pack-f32", *map(str, array.shape), src, dst], check=True)
    data = dst.read_bytes()
    expected = array.shape[0] * ceil_div(array.shape[1], BLOCK) * 9
    if len(data) != expected:
        raise ValueError(f"{name}: packed payload has {len(data)} bytes, expected {expected}")
    return data


def unpack(data, shape):
    rows, width = shape
    blocks = np.frombuffer(data, dtype=np.uint8).reshape(rows, ceil_div(width, BLOCK), 9)
    codes = np.empty((*blocks.shape[:2], BLOCK), dtype=np.int8)
    codes[..., ::2] = blocks[..., :8] & 15
    codes[..., 1::2] = blocks[..., :8] >> 4
    codes[codes >= 8] -= 16
    scale = blocks[..., 8].astype(np.int16) - 127
    return np.ldexp(codes.astype(np.float32), scale[..., None]).reshape(rows, -1)[:, :width]


def overlap_transfers(chunks, weight_bytes):
    """Serial LPDDR port and two L2 transfer slots, with compute overlapping DMA."""
    mem_ready = ceil_div(weight_bytes, MEMORY_BYTES_PER_CYCLE)
    input_ready = mem_ready + ceil_div(chunks[0][0], MEMORY_BYTES_PER_CYCLE)
    mem_ready = input_ready
    compute_done = 0
    for index, (_, write_bytes, compute_cycles) in enumerate(chunks):
        start = max(compute_done, input_ready)
        compute_done = start + compute_cycles
        if index + 1 < len(chunks):
            input_ready = max(mem_ready, start) + ceil_div(chunks[index + 1][0], MEMORY_BYTES_PER_CYCLE)
            mem_ready = input_ready
        mem_ready = max(mem_ready, compute_done) + ceil_div(write_bytes, MEMORY_BYTES_PER_CYCLE)
    return mem_ready


def sum_activity(total, sample):
    for key, current in sample.items():
        if isinstance(current, list):
            previous = total.setdefault(key, [0] * len(current))
            total[key] = [a + b for a, b in zip(previous, current, strict=True)]
        else:
            total[key] = total.get(key, 0) + current


def run_chunk(runner, directory, mode, layout, plan, activation, weights):
    directory.mkdir()
    resident = layout == "resident"
    stream_epilogue = resident and getattr(runner, "v51", False)
    receipts, outputs, results = {}, {}, {}
    reads, writes, local = Counter(), Counter(), Counter()
    for stage in plan["stages"]:
        name = stage["name"]
        residency = stage.copy()
        if not resident:
            residency["weight_stationary"] = False
        if stream_epilogue and name == "gate":
            residency.update(stream_epilogue="gate", up_path=directory / "up/rtl.i32", up_base=receipts["up"]["base"])
        elif stream_epilogue and name == "down":
            residency["stream_epilogue"] = "down"
        if name != "down":
            inputs = activation
            residency["resident_output"] = resident
        else:
            up, gate = (outputs[stage] for stage in STAGES[:2])
            exp = np.exp(-np.abs(gate))
            silu = gate * np.where(gate >= 0, 1.0, exp) / (1.0 + exp)
            product = np.asarray(up * silu, dtype="<f4")
            payload = pack(runner.compiler, directory, "swiglu", product)
            if stream_epilogue:
                streamed = (directory / "gate/streamed.int4-e8m0").read_bytes()
                if streamed != payload:
                    raise ValueError("SwiGLU at the RTL drain differs from the Rust packed reference")
                payload = streamed
            if not resident:
                reads["up_gate_i32"] = len(results["up"]) + len(results["gate"])
                spill = directory / "swiglu-spill.int4-e8m0"
                spill.write_bytes(payload)
                payload = spill.read_bytes()
                reads["swiglu_payload"] = writes["swiglu_payload"] = len(payload)
            else:
                local["swiglu_source_reads"] = len(results["up"]) + (0 if stream_epilogue else len(results["gate"]))
                local["swiglu_payload_write"] = len(payload)
            inputs = unpack(payload, product.shape)
        stage_dir = directory / name
        outputs[name], receipts[name] = runner.matmul(stage_dir, inputs, weights[name], mode, BLOCK, residency)
        raw = (stage_dir / "rtl.i32").read_bytes()
        results[name] = raw
        if not resident and name != "down":
            spill = directory / f"{name}-spill.i32"
            spill.write_bytes(raw)
            outputs[name] = np.ldexp(np.fromfile(spill, dtype="<i4").reshape(outputs[name].shape).astype(np.float64),
                                     receipts[name]["base"])
        observed_write = receipts[name]["lpddr_write_bytes"]
        expected_write = 0 if residency["resident_output"] else receipts[name]["dma_write_bytes"]
        if observed_write != expected_write or receipts[name]["lpddr_read_bytes"]:
            raise ValueError(f"{name}: RTL endpoint counters disagree with the residency commands")
        if observed_write:
            writes[f"{name}_i32"] = observed_write
    results["packed"] = pack(runner.compiler, directory, "output", outputs["down"])
    if stream_epilogue:
        streamed = (directory / "down/streamed.int4-e8m0").read_bytes()
        if streamed != results["packed"]:
            raise ValueError("Down packing at the RTL drain differs from the Rust packed reference")
        results["packed"] = streamed
    writes["packed_output"] = len(results["packed"])
    local["pack_source_read"] = 0 if stream_epilogue else len(results["down"])
    local["packed_output_write"] = len(results["packed"])
    cycles = sum(receipt["cycles"] for receipt in receipts.values())
    epilogue_cycles = ceil_div(outputs["up"].size, EPILOGUE_LANES) + ceil_div(outputs["down"].size, EPILOGUE_LANES)
    return receipts, results, reads, writes, local, cycles, epilogue_cycles


def benchmark(runner, tokens=1024, width=1024, hidden=1024):
    plan_command = "ffn-plan-v51" if getattr(runner, "v51", False) else "ffn-plan-v5"
    plan = json.loads(subprocess.check_output(
        [runner.compiler, plan_command, str(tokens), str(width), str(hidden)], text=True))
    chunk = plan["chunk_tokens"]
    chunks = plan.get("chunks") or [{"row_offset": row, "rows": min(chunk, tokens - row)}
                                    for row in range(0, tokens, chunk)]
    rng = np.random.default_rng(4242)
    inputs = rng.standard_normal((tokens, width), dtype=np.float32)
    weights = {name: rng.standard_normal(shape, dtype=np.float32) / np.float32(np.sqrt(shape[0]))
               for name, shape in (("up", (width, hidden)), ("gate", (width, hidden)), ("down", (hidden, width)))}
    workloads = {}
    for mode, weight_key in (("mx4", "dense_weight_bytes"), ("mx4-2:4", "sparse_weight_bytes")):
        runs = {layout: {"rtl": Counter(), "reads": Counter(weights=plan[weight_key]), "writes": Counter(),
                         "local": Counter(), "rtl_cycles": 0, "epilogue_cycles": 0,
                         "activity": {}, "transfer_schedule": [], "epilogue_tail": 0,
                         "stages": {stage: Counter() for stage in STAGES},
                         "hashes": {stage: hashlib.sha256() for stage in (*STAGES, "packed")}}
                for layout in ("spill", "resident")}
        for item in chunks:
            row, count = item["row_offset"], item["rows"]
            with TemporaryDirectory(prefix="ffn-v5-", dir=runner.root) as scratch:
                directory = Path(scratch)
                source = inputs[row:row + count]
                payload = pack(runner.compiler, directory, "input", source)
                decoded = unpack(payload, source.shape)
                reference = None
                for layout, run in runs.items():
                    receipts, outputs, reads, writes, local, cycles, epilogue = run_chunk(
                        runner, directory / layout, mode, layout, plan, decoded, weights)
                    signature = {name: receipts[name]["base"] for name in STAGES}
                    if reference is None:
                        reference = outputs, signature
                    elif reference != (outputs, signature):
                        raise ValueError(f"{mode} rows {row}..{row + count}: resident and spilled outputs differ")
                    for name, receipt in receipts.items():
                        counts = {key: receipt[key] for key in RTL_COUNTERS}
                        counts.update({key: receipt[key] for key in ("retained_weight_bytes", "borrowed_scale_bytes",
                                                                     "streamed_packed_blocks")
                                       if key in receipt})
                        run["rtl"].update(counts)
                        run["stages"][name].update(counts | {"cycles": receipt["cycles"]})
                        if "switching_activity" in receipt:
                            sum_activity(run["activity"], receipt["switching_activity"])
                    for name, data in outputs.items():
                        run["hashes"][name].update(data)
                    run["reads"].update(reads)
                    run["reads"]["packed_input"] += len(payload)
                    run["writes"].update(writes)
                    run["local"].update(local)
                    run["rtl_cycles"] += cycles
                    run["epilogue_cycles"] += epilogue
                    if layout == "resident" and getattr(runner, "v51", False):
                        # The stream accepts one retired column per cycle. A
                        # 16-column row block is packed at the drain boundary.
                        # Count a two-cycle arithmetic/pack tail per consumer.
                        tail = sum(max(0, receipts[stage]["last_output_cycle"] + 1 + 2 - receipts[stage]["cycles"])
                                   for stage in ("gate", "down"))
                        run["epilogue_tail"] += tail
                        run["transfer_schedule"].append((len(payload), writes.total(), cycles + tail))

        workloads[mode] = {}
        for layout, run in runs.items():
            reads, writes = run["reads"].total(), run["writes"].total()
            transfer = ceil_div(reads, MEMORY_BYTES_PER_CYCLE) + ceil_div(writes, MEMORY_BYTES_PER_CYCLE)
            rtl = run["rtl"]
            if sum(rtl[key] for key in PMU) != run["rtl_cycles"]:
                raise ValueError(f"{mode}/{layout}: PMU phases do not cover every RTL cycle")
            if rtl["compared_outputs"] != tokens * (2 * hidden + width):
                raise ValueError(f"{mode}/{layout}: missing RTL outputs in the FFN schedule")
            cycles = run["rtl_cycles"] + run["epilogue_cycles"] + transfer
            extra = {}
            if run["transfer_schedule"]:
                cycles = overlap_transfers(run["transfer_schedule"], plan[weight_key])
                compute_cycles = run["rtl_cycles"] + run["epilogue_tail"]
                transfer = ceil_div(plan[weight_key], MEMORY_BYTES_PER_CYCLE) + sum(
                    ceil_div(rd, MEMORY_BYTES_PER_CYCLE) + ceil_div(wr, MEMORY_BYTES_PER_CYCLE)
                    for rd, wr, _ in run["transfer_schedule"])
                extra.update(l2_tile_write_bytes=run["stages"]["up"]["dma_write_bytes"],
                             epilogue_tail_cycles=run["epilogue_tail"],
                             modeled_lpddr_nonoverlap_cycles=cycles - compute_cycles,
                             modeled_lpddr_overlap_cycles=transfer - (cycles - compute_cycles),
                             modeled_stream_fifo_bytes=plan["stream_fifo_bytes"],
                             epilogue_implemented_in_tile_rtl=False)
            if run["activity"]:
                if run["activity"]["cycles"] != run["rtl_cycles"]:
                    raise ValueError("activity window does not match the RTL cycle count")
                extra["switching_activity"] = run["activity"]
            workloads[mode][layout] = dict(
                rtl, mode=mode, shape=plan["shape"], cycles=cycles, rtl_cycles=run["rtl_cycles"],
                rtl_array_utilization=rtl["compute_active"] / run["rtl_cycles"],
                array_utilization=rtl["compute_active"] / cycles, epilogue_cycles=run["epilogue_cycles"],
                lpddr_transfer_cycles=transfer, lpddr_read_bytes=reads, lpddr_write_bytes=writes,
                lpddr_traffic_bytes={"read": dict(run["reads"]), "write": dict(run["writes"])},
                lpddr_ops_per_byte=rtl["logical_dense_ops"] / (reads + writes),
                l2_epilogue_bytes=run["local"].total(), l2_epilogue_traffic_bytes=dict(run["local"]),
                resident_bytes=plan["scratch_bytes"] + plan[weight_key], stages=run["stages"],
                final_outputs=tokens * width,
                output_sha256={name: digest.hexdigest() for name, digest in run["hashes"].items()}, **extra)
        result = workloads[mode]["resident"]
        print(f"FFN {mode}: {result['compared_outputs']:,} INT32 outputs agree in both schedules, "
              f"{result['lpddr_ops_per_byte']:.1f} resident LPDDR ops/byte", flush=True)
    return {"plan": plan, "workloads": workloads, "lpddr_bytes_per_cycle": MEMORY_BYTES_PER_CYCLE,
            "modeled_epilogue_lanes": EPILOGUE_LANES}
