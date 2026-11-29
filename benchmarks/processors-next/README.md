# Vexim processor architecture experiments

These implementations advance the [first prototypes](../processors/README.md)
toward different objectives. The controls retain the same software or input
vectors within each experiment.

| Target | Implementation | Architectural comparison |
|---|---|---|
| AI inference | [INT8 matrix accelerator](../processor-ai-next/README.md) | Reuse on-chip weights across multiple output rows and distinguish compute speed from data movement. |
| PC | [Application-class RV64 test platform](../processor-pc-next/README.md) | Use an existing 64-bit application core and check the effects of the new cache lookup on real executable software. |
| Mobile | [CPU plus sensor offload system](../processor-mobile-next/README.md) | Keep the task and input buffer fixed and compare software execution with an SRAM-fed hardware offload. |

## Benchmark scope

- FPGA cycle counts come from simulation. Times derived from post-route Fmax
  are estimates. End-to-end timings depend on the memory system, interfaces
  and clock actually used by the design.
- The native reference is single-threaded C on the AMD EPYC 9V74 exposed
  by the cloud VM. For matrix multiplication, the process is pinned to one
  vCPU and uses AVX-512 VNNI. It checks every output against a scalar
  implementation and hashes the exact FPGA fixture. It reports warm
  prepacked execution and packing plus execution separately.
- Each benchmark records its resource, timing and correctness results.
  Application compatibility, production silicon characteristics and
  mobile energy measurements need platform-specific validation.

## Native matrix reference

A fixture contains 256 signed INT8 values for `A[k][row]` followed by
512 signed INT8 values for `B[k][column]`. Each computes 32 signed INT32
outputs. The compact representation skips a feature only when all eight
of its weights equal zero. VNNI's unsigned-by-signed dot product is
corrected to recover the signed result exactly.

On an x86-64 host with GCC, Python and AVX-512 VNNI and VL, run:

```sh
cpu=$(python3 -c 'import os; print(min(os.sched_getaffinity(0)))')
taskset -c "$cpu" python3 benchmarks/processors-next/native/run.py \
  --output build/processors-next-native \
  build/processor-ai-next/dense.bin build/processor-ai-next/half.bin \
  build/processor-ai-next/quarter.bin build/processor-ai-next/empty.bin
```

Each mode measures seven samples of 200,000 calls against recurring input
vectors. The prepacked mode excludes preparation and file I/O. The packing
mode includes conversion and compaction on each call. Neither includes a
device transfer.

## AI and mobile results

| AI dense 4×8×64 tile | 8-MAC control | 32-MAC accelerator |
|---|---:|---:|
| Compute cycles | 272 | 68 |
| Loader cycles, then drain cycles | 128 + 32 | 128 + 32 |
| LUT4 | 321 | 1,032 |
| ECP5 median routed Fmax | 54.91 MHz | 58.45 MHz |
| Compute time estimate | 4.95 µs | 1.16 µs |
| First local input through last output estimate | 7.88 µs | 3.92 µs |

The 32-MAC accelerator reaches 3.52 GOP/s during dense compute, counting
two operations per multiply-accumulate. Input and result transfer limit the
local end-to-end speedup to about 2×. No routed seed reached the 75 MHz target.
The same dense tile took 17.47 ns on the EPYC with prepacked data, or
355.85 ns with packing included. The EPYC times exclude device transfers.

| Mobile workload | CPU-only cycles | CPU plus offload cycles | CPU → offload estimated at respective routed medians | EPYC measured |
|---|---:|---:|---:|---:|
| Filter 256 sensor samples | 4,161 | 289 | 315.67 → 22.59 µs | 0.248 µs |
| Filter plus concurrent CPU digest | 6,724 | 2,599 | 510.12 → 203.12 µs | 0.399 µs |

The mobile offload costs 330 additional LUT4s and one RAM4K. The overlapped
workload measures contention on shared SRAM, including 29 arbitration
conflicts. These measurements describe cycle savings and area.

## PC application-core results

The CVA6 RV64 integer profile executes the same freestanding program with
the upstream and Vexim-generated HPDcache lookup circuits. The testbench
provides AXI RAM, with either 8 or 32 cycles of modeled read latency.
The simulation copy disables F/D and omits adapter signals absent from
the pinned cache interface.

| Workload | CVA6 cycles, 8-cycle RAM | CVA6 cycles, 32-cycle RAM | EPYC measured |
|---|---:|---:|---:|
| CRC32 | 13,227 | 13,443 | 2.360 µs |
| Sort64 | 8,704 | 9,183 | 0.736 µs |
| 64-bit arithmetic and memory mixing | 69,915 | 94,827 | 6.506 µs |

Both lookup implementations produce the same checksum, cycle count, and
retired instruction count for each case. All 6,552 observed AXI handshakes
matched in cycle and payload. The 64-bit workload shows the
largest sensitivity to memory latency. These are simulation cycles with
a controlled AXI model. Converting them to silicon execution time would
require a routed or measured clock and the target memory system.
