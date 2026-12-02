"""Run actual v4 Verilator inference and save commands, outputs and counters."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import numpy as np


BENCH = Path(__file__).resolve().parent
REPO = BENCH.parents[1]
V3 = BENCH.parent / "vexim-tcu-v3"


def metrics(reference, output):
    x, y = (np.asarray(value, dtype=np.float64).ravel() for value in (reference, output))
    norm = np.linalg.norm(x) * np.linalg.norm(y)
    return {"mse": float(np.mean((x - y) ** 2)),
            "cosine": float(np.dot(x, y) / norm) if norm else float(np.array_equal(x, y))}


def ordinary(a, b, limit):
    """Symmetric per-A-row and per-B-column quantization with floating scales."""
    a, b = a.astype(np.float64), b.astype(np.float64)
    sa = np.max(np.abs(a), axis=1, keepdims=True) / limit
    sb = np.max(np.abs(b), axis=0, keepdims=True) / limit
    sa[sa == 0] = sb[sb == 0] = 1
    qa = np.rint(a / sa).clip(-limit, limit).astype(np.int32)
    qb = np.rint(b / sb).clip(-limit, limit).astype(np.int32)
    return (qa @ qb) * sa * sb


def relu_or_gelu(x, act):
    if act == "relu":
        return np.maximum(0, x)
    if act == "gelu":
        return 0.5 * x * (1 + np.tanh(np.sqrt(2 / np.pi) * (x + 0.044715 * x**3)))
    if act != "identity":
        raise ValueError(f"unsupported activation {act}")
    return x


def layernorm(x):
    x = x.astype(np.float64)
    mu = x.mean(axis=1, keepdims=True)
    z = (x - mu) / np.sqrt(np.mean((x - mu)**2, axis=1, keepdims=True) + 1e-5)
    return np.rint(16 * z).clip(-128, 127).astype(np.int8)


def attention(q, k, v, nheads):
    seq, width = q.shape
    depth = width // nheads
    q, k, v = (x.astype(np.float64).reshape(seq, nheads, depth).transpose(1, 0, 2)
               for x in (q, k, v))
    scores = q @ k.transpose(0, 2, 1) / (256 * np.sqrt(depth))
    scores = np.where(np.tri(seq, dtype=bool), scores, -np.inf)
    prob = np.exp(scores - scores.max(axis=2, keepdims=True))
    prob /= prob.sum(axis=2, keepdims=True)
    return np.rint((prob @ v).transpose(1, 0, 2).reshape(seq, width)).clip(-128, 127).astype(np.int8)


class Runner:
    def __init__(self, root, compiler, simulator, v42=False, v5=False, v51=False):
        self.root = root
        self.compiler = compiler
        self.simulator = simulator
        self.v42 = v42
        self.tiles = 1 if v5 else 4
        self.rows = 32 if v5 else 64
        self.pin_local_b = v5
        self.v51 = v51

    def matmul(self, name, a, b, mode, block, residency=None):
        if residency and (not self.v42 or mode == "int8"):
            raise ValueError("resident tensors require a single v4.2 RTL command")
        if mode == "int8":
            if a.dtype != np.int8 or b.dtype != np.int8:
                raise ValueError("split INT8 expects signed byte inputs")
            shape = [a.shape[0], b.shape[1], a.shape[1]]
            result = np.zeros(shape[:2], dtype=np.float64)
            passes = []
            for start in range(0, shape[2], 1024):
                aa, bb = a[:, start:start + 1024], b[start:start + 1024]
                lo, lo_counts = self.matmul(f"{name}/k{start}-lo", aa, bb, "int8-lo", 16)
                hi, hi_counts = self.matmul(f"{name}/k{start}-hi", aa, bb, "int8-hi", 16)
                correction = 8 * (aa.sum(1, keepdims=True) + bb.sum(0, keepdims=True)) - 64 * aa.shape[1]
                result += lo + 16 * hi + correction
                passes.extend((lo_counts, hi_counts))
            fields = ("cycles", "dma_read_bytes", "dma_write_bytes", "multicast_bytes", "scale_bytes",
                      "core_issue_cycles", "enabled_row_cycles", "compared_outputs")
            if self.v42:
                fields += ("lpddr_read_bytes", "lpddr_write_bytes", "compute_active", "dma_load_stall",
                           "drain_stall", "ctrl_overhead", "dma_compute_overlap_cycles", "drain_compute_overlap_cycles")
            if self.pin_local_b:
                fields += ("retained_weight_bytes",)
            counts = {key: sum(p[key] for p in passes) for key in fields}
            counts.update(shape=shape, rtl_submissions=len(passes), logical_dense_ops=2 * int(np.prod(shape)))
            counts["dense_ops_per_cycle"] = counts["logical_dense_ops"] / counts["cycles"]
            counts["dense_ops_per_dma_byte"] = counts["logical_dense_ops"] / (
                counts["dma_read_bytes"] + counts["dma_write_bytes"])
            result.astype("<i4").tofile(self.root / name / "combined.i32")
            (self.root / name / "counters.json").write_text(json.dumps(counts, indent=2) + "\n")
            return result, counts
        root = self.root / name
        root.mkdir(parents=True, exist_ok=True)
        a = np.asarray(a, dtype=np.int8 if a.dtype == np.int8 else "<f4")
        b = np.asarray(b, dtype=a.dtype)
        m, k = a.shape
        inner, n = b.shape
        if inner != k:
            raise ValueError(f"matrix dimensions disagree for {name}")
        dtype = "i8" if a.dtype == np.int8 else "f32"
        a.tofile(root / "a.bin")
        b.tofile(root / "b.bin")
        stationary = self.v51 and residency and residency.get("resident_b") and residency.get("weight_stationary", True)
        if stationary:
            suffix = "vxm9"
        elif self.pin_local_b:
            suffix = "vxm8"
        elif residency:
            suffix = "vxm7" if residency.get("resident_b") else "vxm6"
        else:
            suffix = "vxm5" if self.v42 else "vxm4"
        command = root / f"commands.{suffix}"
        output = root / "rtl.i32"
        options = ["--v42"] if self.v42 else []
        if stationary:
            options.append("--weight-stationary")
        elif self.pin_local_b:
            options.append("--pin-local-b")
        for key, flag in (("resident_a", "--resident-a"), ("resident_b", "--resident-b"),
                          ("resident_output", "--resident-output")):
            if residency and residency.get(key):
                options.append(flag)
        subprocess.run([self.compiler, *options, str(m), str(n), str(k), mode, str(block), dtype,
                        root / "a.bin", root / "b.bin", command], check=True)
        simulator_options = []
        drain = residency.get("stream_epilogue") if residency else None
        if self.v51 and drain == "gate":
            simulator_options = ["--stream-swiglu", residency["up_path"], str(residency["up_base"]),
                                 root / "streamed.int4-e8m0"]
        elif self.v51 and drain == "down":
            simulator_options = ["--stream-pack", root / "streamed.int4-e8m0"]
        result = subprocess.check_output([self.simulator, command, output, *simulator_options], text=True)
        counters = json.loads(result)
        ops = 2 * m * n * k
        dma = counters["dma_read_bytes"] + counters["dma_write_bytes"]
        counters.update(shape=[m, n, k], mode=mode, block=block,
                        logical_dense_ops=ops, dense_ops_per_cycle=ops / counters["cycles"],
                        dense_ops_per_dma_byte=ops / dma,
                        active_row_fraction=counters["enabled_row_cycles"] / (self.rows * counters["cycles"]))
        if "compute_active" in counters:
            assert sum(counters[key] for key in ("compute_active", "dma_load_stall", "drain_stall",
                                                "ctrl_overhead")) == self.tiles * counters["cycles"]
            counters["array_utilization"] = counters["compute_active"] / (self.tiles * counters["cycles"])
        (root / "counters.json").write_text(json.dumps(counters, indent=2) + "\n")
        actual = np.fromfile(output, dtype="<i4").reshape(m, n)
        return np.ldexp(actual.astype(np.float64), counters["base"]), counters

    def graph(self, name, graph, mode, block):
        tensors = {}
        counts = []
        for line in graph.read_text().splitlines():
            op, *tokens = line.split()
            if op == "input":
                dst, rows, width, filename = tokens
                tensors[dst] = np.fromfile(graph.parent / filename, dtype=np.int8).reshape(int(rows), int(width))
            elif op == "linear":
                src, dst, width, _, act, shift, w_file, bias_file = tokens
                a = tensors[src]
                b = np.fromfile(graph.parent / w_file, dtype=np.int8).reshape(a.shape[1], int(width))
                bias = np.fromfile(graph.parent / bias_file, dtype="<i4")
                layer_mode = mode.get(dst, "int8") if isinstance(mode, dict) else mode
                if layer_mode == "int4":
                    product = ordinary(a, b, 7)
                elif layer_mode == "cpu":
                    product = a.astype(np.float64) @ b.astype(np.float64)
                else:
                    product, receipt = self.matmul(f"{name}/{dst}", a, b, layer_mode, block)
                    counts.append(receipt)
                # Quantized ONNX uses ReLU before requantizing.  For the
                # Transformer, GELU receives the layer's real (scaled) output.
                x = relu_or_gelu((product + bias) / (1 << int(shift)), act)
                tensors[dst] = np.rint(x).clip(-128, 127).astype(np.int8)
            elif op == "layernorm":
                src, dst = tokens
                tensors[dst] = layernorm(tensors[src])
            elif op == "attention":
                q, k, v, dst, heads = tokens
                tensors[dst] = attention(tensors[q], tensors[k], tensors[v], int(heads))
            elif op == "add":
                left, right, dst = tokens
                tensors[dst] = (tensors[left].astype(np.int16) + tensors[right]).clip(-128, 127).astype(np.int8)
            elif op == "output":
                dst, = tokens
                root = self.root / name
                root.mkdir(parents=True, exist_ok=True)
                tensors[dst].tofile(root / "model-output.int8")
                stats = {key: sum(item[key] for item in counts) for key in
                         ("cycles", "logical_dense_ops", "dma_read_bytes", "multicast_bytes", "dma_write_bytes",
                          "scale_bytes", "core_issue_cycles", "enabled_row_cycles", "compared_outputs")}
                if counts:
                    stats["dense_ops_per_cycle"] = stats["logical_dense_ops"] / stats["cycles"]
                    stats["dense_ops_per_dma_byte"] = stats["logical_dense_ops"] / (
                        stats["dma_read_bytes"] + stats["dma_write_bytes"])
                return tensors[dst], stats
            else:
                raise ValueError(f"unsupported graph operator {op}")
        raise ValueError(f"missing output in {graph}")


def stress(runner):
    """Same magnitudes and seeded input for every format, few hot K channels."""
    rng = np.random.default_rng(62044)
    typical = rng.normal(0, 1, size=(48, 256)).astype(np.float32)
    weights = rng.normal(0, 0.35, size=(256, 48)).astype(np.float32)
    answer = {}
    for scale in (10, 20, 30):
        a = typical.copy()
        a[:, [19, 89, 144, 230]] *= scale
        reference = a @ weights
        answer[scale] = {f"int{bits}": metrics(reference, ordinary(a, weights, (1 << (bits - 1)) - 1))
                         for bits in (4, 8)}
        for mode, block in (("mx4", 16), ("mx4-2:4", 16)):
            output, counts = runner.matmul(f"outliers/{scale}/{mode}-{block}", a, weights, mode, block)
            answer[scale][f"{mode}-{block}"] = metrics(reference, output) | counts
    assert answer[30]["mx4-16"]["mse"] < answer[30]["int4"]["mse"]
    return answer


def checks(runner):
    # Deliberately cover both INT8 signs, K tail/padding and row/column boundaries.
    rng = np.random.default_rng(2068)
    a = rng.integers(-128, 128, (17, 65), dtype=np.int8)
    b = rng.integers(-128, 128, (65, 19), dtype=np.int8)
    a[0, :4] = [-128, 127, -128, 127]
    b[:4, 0] = [-128, 127, 127, -128]
    actual, baseline = runner.matmul("checks/int8-tail", a, b, "int8", 16)
    np.testing.assert_array_equal(actual, a.astype(np.int32) @ b.astype(np.int32))

    pruned = b.copy()
    for start in range(0, len(pruned), 4):
        pruned[start + 1:start + 3] = 0
    dense, dense_counts = runner.matmul("checks/same-weights-dense", a, pruned, "mx4", 16)
    sparse, sparse_counts = runner.matmul("checks/same-weights-sparse", a, pruned, "mx4-2:4", 16)
    np.testing.assert_array_equal(dense, sparse)
    zero, zero_counts = runner.matmul("checks/zero-a", np.zeros_like(a), b, "mx4", 16)
    assert not np.count_nonzero(zero) and zero_counts["enabled_row_cycles"] == (6 if runner.v42 else 5) * runner.rows

    # Same retained weights, full 2x2 utilization and sufficient K to expose
    # actual payload and fold costs. Exact v2/v3 benchmark shape.
    a = rng.integers(-96, 97, (64, 256), dtype=np.int8)
    b = rng.integers(-63, 64, (256, 64), dtype=np.int8)
    b[1::4] = b[2::4] = 0
    _, tiled_int8 = runner.matmul("checks/gemm64-int8", a, b, "int8", 16)
    dense, tiled_dense = runner.matmul("checks/gemm64-mx4", a, b, "mx4", 16)
    sparse, tiled_sparse = runner.matmul("checks/gemm64-sparse", a, b, "mx4-2:4", 16)
    np.testing.assert_array_equal(dense, sparse)

    # Exercise the highest SRAM addresses, the last E8M0 scale and K padding.
    long_a = rng.integers(-128, 128, (2, 2047), dtype=np.int8)
    long_b = rng.integers(-128, 128, (2047, 3), dtype=np.int8)
    long_b[1::4] = long_b[2::4] = 0
    long_dense, max_depth = runner.matmul("checks/max-depth-dense", long_a, long_b, "mx4", 16)
    long_sparse, _ = runner.matmul("checks/max-depth-sparse", long_a, long_b, "mx4-2:4", 16)
    np.testing.assert_array_equal(long_dense, long_sparse)
    # Force positive and negative alignment shifts across multiple blocks.
    exponents = np.repeat([-35, -5, 0, 8, 24], 16)
    separated = np.ldexp(rng.uniform(-1, 1, (3, 80)), exponents).astype(np.float32)
    mixed_weights = rng.uniform(-1, 1, (80, 7)).astype(np.float32)
    _, shifts = runner.matmul("checks/shift-range", separated, mixed_weights, "mx4", 16)
    return {"int8_tail": baseline, "matched_dense": dense_counts, "matched_sparse": sparse_counts,
            "zero": zero_counts, "gemm64_int8": tiled_int8, "gemm64_dense": tiled_dense,
            "gemm64_sparse": tiled_sparse, "max_depth": max_depth, "shift_range": shifts}


def gemm1024(runner):
    rng = np.random.default_rng(2068)
    a = rng.integers(-96, 97, (1024, 1024), dtype=np.int8)
    b = rng.integers(-63, 64, (1024, 1024), dtype=np.int8)
    b[1::4] = b[2::4] = 0
    dense, dense_counts = runner.matmul("gemm1024/mx4", a, b, "mx4", 16)
    sparse, sparse_counts = runner.matmul("gemm1024/mx4-2:4", a, b, "mx4-2:4", 16)
    np.testing.assert_array_equal(dense, sparse)
    return {"dense": dense_counts, "sparse": sparse_counts}


def fused_ffn(runner):
    """Feed the actual RTL intermediate values through a modeled L2 workspace."""
    tokens, width, hidden = 32, 256, 512
    plan = json.loads(subprocess.check_output(
        [runner.compiler, "ffn-plan", str(tokens), str(width), str(hidden)], text=True))
    rng = np.random.default_rng(4242)
    activation = rng.standard_normal((tokens, width), dtype=np.float32)
    weights = {name: rng.standard_normal(shape, dtype=np.float32) / np.float32(np.sqrt(shape[0]))
               for name, shape in (("up", (width, hidden)), ("gate", (width, hidden)), ("down", (hidden, width)))}
    results = {}
    # Scalar SiLU/product/requantization is behavioral. Charge 16 activation
    # positions per cycle in both schedules and expose the allowance.
    epilogue_cycles = (tokens * hidden + 15) // 16
    for mode in ("mx4", "mx4-2:4"):
        reference = None
        runs = {}
        for layout in ("spill", "resident"):
            resident = layout == "resident"
            inputs = {"up": activation, "gate": activation}
            outputs = {}
            stages = {}
            for stage in plan["stages"]:
                name = stage["name"]
                if name == "down":
                    gate = outputs["gate"]
                    inputs[name] = (outputs["up"] * gate / (1 + np.exp(-gate))).astype("<f4")
                outputs[name], stages[name] = runner.matmul(
                    f"fused-ffn/{mode}/{layout}/{name}", inputs[name], weights[name],
                    mode, 16, stage if resident else None)
            if resident:
                np.testing.assert_array_equal(outputs["down"], reference)
                assert stages["up"]["lpddr_write_bytes"] == stages["gate"]["lpddr_write_bytes"] == 0
            else:
                reference = outputs["down"]
            summary = {key: sum(stats[key] for stats in stages.values())
                       for key in ("cycles", "logical_dense_ops", "dma_read_bytes", "dma_write_bytes",
                                   "lpddr_read_bytes", "lpddr_write_bytes")}
            prologue = plan["input_bytes"] if resident else 0
            epilogue_reads = 2 * plan["hidden_bytes"]
            epilogue_writes = tokens * hidden * 9 // 16
            if not resident:
                summary["lpddr_read_bytes"] += epilogue_reads
                summary["lpddr_write_bytes"] += epilogue_writes
                summary["cycles"] += (epilogue_reads + epilogue_writes + 31) // 32
            summary["lpddr_read_bytes"] += prologue
            summary["cycles"] += (prologue + 31) // 32 + epilogue_cycles
            summary.update(mode=mode, stages=stages, input_prologue_bytes=prologue,
                           epilogue_cycles=epilogue_cycles,
                           l2_epilogue_bytes=epilogue_reads + epilogue_writes if resident else 0,
                           resident_bytes=plan["resident_bytes"] if resident else 0)
            runs[layout] = summary
        results[mode] = runs
    return {"plan": plan, "workloads": results}


def build(root, image, v42=False, profile=False, sram_drain=False, registered_io=False, v5=False, v51=False):
    compiler = root / "rust/release/vexim-nn"
    subprocess.run(["cargo", "build", "--offline", "--release", "--target-dir", root / "rust",
                    "--manifest-path", BENCH / "vexim-nn/Cargo.toml"], check=True)
    top = "vexim_tcu_v42_mesh" if v42 else "vexim_tcu_v4_mesh"
    files = (("tile.sv", "tile_v42.sv", "mesh_v42.sv", "simulate_v42.cpp") if v42 else
             ("tile.sv", "mesh.sv", "simulate.cpp"))
    options = ["-DTCU4_PROFILE", "-CFLAGS", "-DTCU4_PROFILE"] if profile else []
    if sram_drain:
        options.append("-DTCU4_SRAM_DRAIN")
    if registered_io:
        options.extend(["-DTCU4_REGISTERED_IO", "-CFLAGS", "-DTCU4_REGISTERED_IO"])
        files += ("tile_v42_io.sv",)
    if v5:
        top = "vexim_tcu_v5_tile"
        files = ("tile.sv", "tile_v42.sv", "../vexim-tcu-v5/tile.sv", "simulate_v42.cpp")
        options = ["-DTCU4_SRAM_DRAIN", "-CFLAGS", "-DTCU5_TILE32 -DTCU4_REGISTERED_IO",
                   "--prefix", "Vvexim_tcu_v42_mesh", "--output-split", "5000",
                   "--output-split-cfuncs", "200", "-MAKEFLAGS", "OPT_FAST=-O1 OPT_SLOW=-O0"]
    if v51:
        files += ("../vexim-tcu-v5/pe_v51.sv",)
        options.extend(["-DTCU5_V51", "-CFLAGS", "-DTCU5_V51"])
    args = ["-Wno-fatal", *options, "--cc", "--exe", "--build", "-j", "2",
            "--Mdir", "/out/verilator", "--top-module", top] + [
                f"/repo/benchmarks/{BENCH.name}/{file}" for file in files]
    with (root / "verilator.log").open("w") as log:
        subprocess.run(["docker", "run", "--rm", "-v", f"{REPO}:/repo:ro", "-v", f"{root}:/out",
                        "--entrypoint", "verilator", image, *args], stdout=log, stderr=subprocess.STDOUT, check=True)
    executable = "Vvexim_tcu_v42_mesh" if v5 else f"V{top}"
    return compiler, root / "verilator" / executable


def main(v5=False, fused_benchmark=fused_ffn):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--digits-dir", type=Path, help="use existing v3 ONNX model, inputs, labels and outputs")
    parser.add_argument("--reuse-build", action="store_true")
    parser.add_argument("--image", default="vexim-tcu-h100")
    revision = parser.add_mutually_exclusive_group()
    revision.add_argument("--v42", action="store_true", help="build and execute the pipelined v4.2 RTL and VXM5")
    revision.add_argument("--profile", action="store_true", help="profile v4.1 with RTL cycle categories")
    parser.add_argument("--sram-drain", action="store_true", help="buffer completed v4.2 outputs in SRAM")
    parser.add_argument("--registered-io", action="store_true", help="register v4.2 output and diagnostic ports")
    parser.add_argument("--fused-ffn", action="store_true", help="compare on-chip and spilled SwiGLU FFN schedules")
    if v5:
        parser.add_argument("--ffn-tokens", type=int, default=1024, help="v5 SwiGLU batch size (1..4096)")
        parser.add_argument("--v51", action="store_true", help="run the v5.1 clock-gated tile")
    parser.add_argument("--gemm1024", action="store_true", help="include the instrumented dense and 2:4 1024-cube GEMM")
    args = parser.parse_args()
    v51 = v5 and args.v51
    if v5 and args.profile:
        parser.error("the v4.1 profiler is not available for v5")
    if v5 and not 1 <= args.ffn_tokens <= 4096:
        parser.error("--ffn-tokens must be between 1 and 4096")
    args.v42 = args.v42 or v5
    if args.sram_drain and not args.v42:
        parser.error("--sram-drain requires --v42")
    if args.registered_io and not args.v42:
        parser.error("--registered-io requires --v42")
    if args.fused_ffn and not args.v42:
        parser.error("--fused-ffn requires --v42")
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if args.reuse_build:
        top = "Vvexim_tcu_v42_mesh" if args.v42 else "Vvexim_tcu_v4_mesh"
        compiler, simulator = root / "rust/release/vexim-nn", root / "verilator" / top
    else:
        compiler, simulator = build(root, args.image, args.v42, args.profile, args.sram_drain, args.registered_io, v5, v51)
    runner = Runner(root, compiler, simulator, args.v42, v5, v51)

    suite = {"checks": checks(runner)}
    print("RTL equivalence and zero isolation checks passed", flush=True)
    if args.gemm1024:
        suite["gemm1024"] = gemm1024(runner)
        print("1024-cube dense and sparse RTL outputs match bit for bit", flush=True)
    if args.fused_ffn:
        options = {"tokens": args.ffn_tokens} if v5 else {}
        suite["fused_ffn"] = fused_benchmark(runner, **options)
        print("Spilled and resident SwiGLU schedules match bit for bit", flush=True)
    suite["outliers"] = stress(runner)
    print("Outlier stresses passed", flush=True)

    digits = args.digits_dir or root / "digits/model"
    if not args.digits_dir:
        subprocess.run([sys.executable, V3 / "model_digits.py", digits], check=True)
    onnx_path = digits / "digits.onnx"
    subprocess.run([sys.executable, V3 / "import_onnx.py", onnx_path, digits / "pixels.int8",
                    root / "digits/import"], check=True)
    gold = np.fromfile(digits / "onnx-logits.int8", dtype=np.int8).reshape(-1, 10)
    labels = np.loadtxt(digits / "labels.txt", dtype=np.int64)
    suite["digits_onnx_sha256"] = hashlib.sha256(onnx_path.read_bytes()).hexdigest()
    suite["digits"] = {"onnx_reference": {"hits": int(np.count_nonzero(gold.argmax(1) == labels)),
                                          "samples": len(labels)}}
    digit_modes = (("split-int8", "int8", 16), ("int4", "int4", 16),
                   ("mx4-16", "mx4", 16), ("mx4-2:4-16", "mx4-2:4", 16),
                   ("int8-hidden", {"logits": "mx4"}, 16), ("int8-logits", {"hidden": "mx4"}, 16))
    for name, mode, block in digit_modes:
        logits, counts = runner.graph(f"digits/{name}", root / "digits/import/model.graph", mode, block)
        if mode == "int8":
            np.testing.assert_array_equal(logits, gold)
        suite["digits"][name] = {"hits": int(np.count_nonzero(logits.argmax(1) == labels)),
                                  "samples": len(labels), "identical_logits": int(np.count_nonzero(logits == gold)),
                                  **metrics(gold, logits), **counts}
    print("Digits ONNX inference passed; INT8 logits exactly match ONNX", flush=True)

    subprocess.run([sys.executable, V3 / "demo.py", root / "transformer/graph"], check=True)
    graph = root / "transformer/graph/transformer.graph"
    reference, _ = runner.graph("transformer/cpu", graph, "cpu", 16)
    suite["transformer"] = {}
    for mode, block in (("int8", 16), ("int4", 16), ("mx4", 16), ("mx4-2:4", 16)):
        name = f"{mode}-{block}"
        output, counts = runner.graph(f"transformer/{name}", graph, mode, block)
        if mode == "int8":
            np.testing.assert_array_equal(output, reference)
        suite["transformer"][name] = metrics(reference, output) | counts
    print("Transformer QKV and FFN RTL equivalence passed", flush=True)
    (root / "simulation.json").write_text(json.dumps(suite, indent=2) + "\n")


if __name__ == "__main__":
    main()
