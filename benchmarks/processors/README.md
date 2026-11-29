# Vexim processor prototypes

These three designs exercise separate architecture goals. Each benchmark
compares against a control at the same functionality and checks outputs before
reporting performance.

| Target | Hardware design | Primary question |
|---|---|---|
| AI inference | [INT8 GEMV accelerator](../processor-ai/README.md) | How much can batch-one execution gain by skipping whole input rows whose weights are zero? |
| PC | [RISC-V pipeline with a dynamic branch predictor](../processor-pc/README.md) | Does the reduction in control stalls translate to lower execution time after routing? |
| Mobile | [RISC-V pipeline with operand isolation](../processor-mobile/README.md) | Can execution logic switch less while preserving the same workload and cycle count? |

## How to compare

Run each design's own benchmark for the exact firmware or INT8 inputs,
simulation assertions, synthesis target, seeds and native executable.
For the AI kernel, use the same signed INT8 inputs and exact INT32 outputs on
both platforms. The native benchmark uses AVX-512 VNNI in a single pinned
thread on an AMD EPYC 9V74 exposed by the cloud VM. Fixture packing and
transport are outside the timed native loop. Keep FPGA input preload and
streaming protocol costs separate when comparing to native times.

For the RISC-V cores, identical instruction retirement and memory transaction
traces establish that the RTL variants performed the same work. Native x86-64
and RV32I use the same C algorithms and inputs. Native time is directly
measured and FPGA time is calculated from simulated cycles and routed
frequency. The frequency, cycle count and completion time all matter.
The native loop includes its call and checksum check, while the RTL window
uses the firmware mailbox and includes the return and completion store.

For mobile, the activity counter is a diagnostic for the monitored RTL
signals. A power claim requires data from a physical implementation or
a power model with cell capacitance and switching activity. The EPYC
measurements provide context for throughput on these workloads.

## Measured design tradeoffs

**AI.** The 22-bit physical accumulator preserves the INT32 interface for
up to 64 INT8 products. The core uses 193 LUT4s, 377 flip-flops, eight DSPs
and one RAM block. The 32-bit accumulator control uses 273 LUT4s and 457
flip-flops with the same DSP and RAM counts. The narrower implementation
routed at a 52.34 MHz median in the serial timing wrapper. The quarter-density
compact stream takes 18 cycles from accepted start to result valid, versus
66 cycles for a dense stream. At median Fmax that is about 344 ns versus
1,261 ns. The 64-cycle activation preload, preparation, and host transfer
are outside those figures.

**PC.** The predictor reduces the CRC32 workload from 21,260 to 17,684
cycles and the sort workload from 13,591 to 11,063 cycles. The three-stage
SoC grows from 1,237 to 1,762 LUT4s, with 12 RAM blocks in both. Median
clock falls from 14.52 to 12.90 MHz. At the respective routed frequencies
the predicted core is about 6% faster for CRC32 and 8% faster for sort.
All three routing seeds met 12 MHz.

**Mobile.** Operand isolation reduces sampled transitions by 53% for CRC32,
74% for sort, and 65% for the sensor workload. The simulations match at
21,260, 13,591 and 6,812 cycles, respectively. Its SoC grows from 1,226 to
1,320 LUT4s and the median routed clock falls from 15.12 to 13.94 MHz.
Both meet the 12 MHz board target in all three seeds. At that clock the
workloads have equal completion time. At each design's median routed
frequency the isolated design takes about 8% longer.

## Native high-end reference

The FPGA estimates below use the routed median for the selected variant.
The x86 times come from a single vCPU of the AMD EPYC 9V74, with sequential,
affinity-pinned native runs. All operations use the same numerical inputs.

| Selected FPGA variant and workload | FPGA estimate | EPYC measured median |
|---|---:|---:|
| AI 22-bit, dense signed INT8 GEMV | 1,261 ns | 4.78 ns |
| AI 22-bit, 25% density, compact stream | 344 ns | 1.90 ns |
| PC dynamic predictor, CRC32 | 1,371 µs | 2.36 µs |
| PC dynamic predictor, sort64 | 858 µs | 0.657 µs |
| Mobile operand isolation, sensor | 489 µs | 0.568 µs |

The AI timing comparison uses prepacked CPU inputs and excludes FPGA
activation preload, with the timing-window details above. The underlying
FPGA data is in `build/processor-ai/results.json`,
`build/processor-pc/results.json` and `build/processor-mobile/results.json`.
The pinned native samples are in `build/processor-ai-native-pinned/results.json`
and `build/processors-reference/results.json`. Follow each linked benchmark to
reproduce its tool invocations, fixtures and checks.
