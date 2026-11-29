# Output-stationary INT8 GEMM tile

This prototype computes an up-to-4×8 output tile with at most 64 features per
output. The engine keeps packed activations and indexed weights in separate
local memories. Each loaded weight record is broadcast across the available
row lanes, and each activation is broadcast across eight output channels.
Partial sums stay in the individual Vexim MAC lanes until the tile drains.
The same control exposes one, two or four parallel row lanes at elaboration,
corresponding to eight, sixteen or thirty-two MACs. A matrix larger than one
tile requires host-side subdivision and accumulation.

A packed weight record can omit a feature if its weights are all zero in the
output tile. Each stored record carries the index into the activation bank.
This preserves the exact dense result while reducing the number of weight
writes and on-chip issue cycles. Partial edge tiles gate updates to inactive
rows and output channels. The engine reuses the previously verified 22-bit
Vexim accumulator. A signed INT8 product lies in [-16,256, 16,384], and the
sum of at most 64 products fits in 22 signed bits. The output is sign-extended
to INT32.

## Interface

Transfers occur on a rising edge when both valid and ready are asserted.

- Load activations at a 6-bit feature index. The four signed activation bytes
  occupy the low 32 data bits, with row zero in the low byte.
- Load weights at a compact slot index. The eight signed weight bytes occupy
  all 64 data bits, with column zero in the low byte. The separate feature
  index is the activation address. Place initialized weight records in the
  slots from zero through the term count minus one. Every referenced
  activation index must have been loaded. The loader has priority over a
  start request while idle, and the two memories retain their contents on
  reset.
- Start with 1–4 rows, 1–8 columns and 0–64 weight records. A zero-record job
  emits zeros. An invalid shape keeps the start interface unready. Use only
  the supported elaboration constants `ROW_LANES=1,2,4`.
- Results arrive in row-major order with their coordinates. The engine holds
  the complete output beat while the receiver stalls. The last output
  handshake releases the job slot. Reset aborts the active job.

## Verification and cycle measurements

A Python integer reference checks the same 53 tiles and 812 output words
in each hardware configuration. The suite covers both sparse and dense
layouts, signed extremes, partial tiles, output backpressure, invalid shapes,
repeated starts and reset with an in-flight tile. Signed extreme tests
include 64 products of -128 × -128 in every lane.

The performance samples all use 4×8×64, with input offered and output consumed
every eligible cycle. The serialized control uses the same memories and
physical eight-MAC row, replaying the on-chip operands for the other rows.
At 64 active terms, the control issues 256 paired local operand reads for
one tile. Four parallel row lanes issue 64 paired reads for the same tile.

| Row lanes | MACs | Dense load cycles | Dense compute cycles | Dense drain cycles | Dense start to last output cycles | 25% active compact load / compute / drain |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 8 | 128 | 272 | 32 | 304 | 80 / 80 / 32 |
| 2 | 16 | 128 | 136 | 32 | 168 | 80 / 40 / 32 |
| 4 | 32 | 128 | 68 | 32 | 100 | 80 / 20 / 32 |

Compute cycles sum the intervals used for clearing, operand reads and MAC
pipeline work across all row groups. Drain cycles count the 32 accepted
32-bit output words. The start-to-last measurement is from the accepted
start edge through the final output edge and excludes the load phase.
The inclusive load-to-output time adds the loader transactions and one
cycle for the accepted start.

The loader ingests 256 activation bytes and 512 weight bytes for a dense
tile, with 384 feature-index bits stored alongside the weights. The 25% case
loads the same activations and 128 weight bytes with 96 index bits. The
report measures the payload delivered per accepted load cycle and the
32-bit output payload per drain cycle. These figures use modeled local
interface transfers and routed Fmax. Actual board latency, external memory
bandwidth, operating-system integration and power remain unmeasured.

## Routed comparison

Yosys 0.33 synthesized the standalone engine and the shared four-pin timing
wrapper on ECP5. nextpnr-ecp5 0.6 routed the wrapper on the LFE5U-85F,
CABGA381, speed grade 6, with router2 and automatic pin placement. All three
seeds routed for each variant, with median Fmax shown below. The 75 MHz
constraint remained unmet. The interface and timing wrapper represent
fixed on-chip I/O and exclude physical board transport.

| Row lanes | Standalone LUT4 | FF | DSP multipliers | BRAM | Median Fmax | Dense compute | Dense load to last output | Dense useful compute GOP/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 321 | 479 | 8 | 3 | 54.91 MHz | 4.953 µs | 7.885 µs | 0.83 |
| 2 | 538 | 782 | 16 | 3 | 54.84 MHz | 2.480 µs | 5.416 µs | 1.65 |
| 4 | 1,032 | 1,389 | 32 | 3 | 58.45 MHz | 1.163 µs | 3.918 µs | 3.52 |

GOP/s counts a product and an addition as two operations and divides by
compute time. Including load and drain, the four-lane dense estimate is
2.01× faster than the serialized control. The parallel design preserves
the three BRAMs and uses four times as many multipliers.

For the four-lane tile, the dense preload transfers 816 bytes of meaningful
information, including feature indices. The 25% compact preload transfers
396 bytes. At median Fmax, input payload rates average 2.98 Gbit/s and
2.31 Gbit/s respectively across their load phases, and the packed output
stream carries 1.87 Gbit/s during drain.

## Native comparison

The AMD EPYC 9V74 runs the same 768 input bytes per fixture, confirmed by
SHA-256. The AVX-512 VNNI run pins execution to one logical CPU and checks
the result against a scalar oracle. It measures seven warm samples for
both a prepared kernel and packing plus compute. The FPGA estimates use
cycle counts and the four-lane median routed Fmax, including all 32
result writes in the load-to-last column.

| Case | FPGA compute estimate | FPGA load to last estimate | EPYC prepared kernel | EPYC pack and compute |
|---|---:|---:|---:|---:|
| Dense | 1,163 ns | 3,918 ns | 17.47 ns | 355.85 ns |
| 25% active, compact | 342 ns | 2,276 ns | 5.89 ns | 146.51 ns |

The host baseline is faster on these small tiles. Hardware host-side
packing and board transport are outside the FPGA estimate. The comparison
does not include a GPU or a complete model inference benchmark.

## Reproduction

From the Vexim checkout:

```sh
cargo build --locked
docker build -f benchmarks/Dockerfile -t vexim-benchmarks .
docker build -t vexim-processor-ai-next benchmarks/processor-ai-next
docker run --rm --network none --user "$(id -u):$(id -g)" \
  --mount "type=bind,source=$PWD,target=/src" -w /src vexim-processor-ai-next \
  python3 benchmarks/processor-ai-next/run.py --compiler target/debug/veximc \
  --output build/processor-ai-next --seeds 3
```

With Icarus, Yosys and nextpnr-ecp5 installed, the Python runner also works
directly. Use `--sim-only` for functional tests or `--lanes 1 4` for a subset.
The output contains the emitted Vexim lane, oracle fixture words, native
binary fixtures, simulation logs, synthesized netlists, per-seed placement
and timing reports and `results.json`. Native fixtures store 256 K-major
activation bytes followed by 512 K-major weight bytes.

Run the [native VNNI benchmark](../processors-next/native/run.py) on an
x86 host with AVX-512 VNNI and AVX-512 VL:

```sh
taskset -c 0 python3 benchmarks/processors-next/native/run.py --output build/processors-next-native \
  build/processor-ai-next/{dense,half,quarter,empty}.bin
```

Pick another permitted CPU if logical CPU 0 is unavailable.
