# Vexim-TCU v1

A batch-one, fixed-tile INT8 accelerator with a 16×16 weight-stationary
systolic array, 64 KiB of ping-pong operand SRAM, a fused INT8 epilogue,
and four 64-bit PMU counters. The synthesizable DUT is generated entirely
as Vexim. The routing wrapper is SystemVerilog and the Verilator driver,
memory model and independent numerical reference are C++.

## Architecture

- **Array.** The PE registers horizontal INT8 activations and the vertical
  partial sum. All 256 products use three pipeline stages before the
  vertical addition. The sum for a single 16-term K block is signed
  20-bit, sufficient for every possible signed INT8 input. Inter-block
  partial sums are stored and accumulated as INT32. Seven PE rows map
  to DSPs. The other nine use pipelined LUT multipliers. ECP5 has 156
  physical multipliers in this density. The design uses one multiplier
  per mapped PE and two per lane for the epilogue scale.
- **SRAM and DMA.** Four logical 16 KiB banks hold activations and
  weights for the active and loading tiles. A beat is 16 bytes.
  The active banks expose a combined width of 32 bytes per cycle.
  The weight-stationary schedule consumes weights while loading PE
  registers and consumes activations in the following phase. Loading
  a different pair can proceed while execution or a store is active.
  Starting a ready tile changes the bank selection on that edge. Logical
  banks are striped across ECP5 EBRs to provide the depth and width.
- **Epilogue.** Six registered stages apply INT32 bias addition, ReLU,
  signed INT8 scale multiplication, arithmetic right shift, and
  signed INT8 saturation. The INT40 product preserves the intermediate
  range. The final bytes are written straight to the output buffer.
- **Commands.** Four parallel 32-bit fields form the 128-bit command
  interface. The load and execute lanes have separate ready handshakes.
  Vector and store fields are captured with an execute command and the
  controller schedules the epilogue and destination write for the final K
  block. A previous output tile can be stored while the next tile computes.
  This is a fixed-tile command interface.
- **PMU.** The clocked counters record accepted start through final
  external write, cycles in which the array is issuing useful terms,
  and bytes accepted on the DMA read-response and write interfaces. An
  active cycle can have unfilled slots during wavefront startup and drain.
  The report gives both the active-cycle fraction and the ratio of useful
  operations to total MAC slot capacity.

### Command and memory contract

| Field | Bits |
|---|---|
| DMA load | bit 0 valid, bit 1 ping-pong pair, bits 7:2 local tile slot, bits 31:8 external beat address |
| Execute | bit 0 valid, bit 1 first K block, bit 2 last K block, bit 3 last job tile, bit 4 pair, bits 10:5 slot |
| Vector | bits 7:0 signed scale multiplier, bits 13:8 arithmetic shift |
| Store | bits 31:1 external destination beat address |

The driver loads 16 consecutive activation beats followed by 16 weight
beats. DMA read responses are in request order and held until accepted.
Execute refers to the slot loaded in its selected pair, and preserves the
accumulator in place for non-first K blocks. Commands cover dense tiles
whose dimensions are multiples of 16. Bias registers are written before a
job. The workload driver uses one 16-column bias vector repeated across
output tiles. The convolution benchmark uses 64 input and 64 output
channels, stride 1 and one-pixel zero padding. The driver performs im2col
on the host. Its memory model supplies the resulting tile data.

## Reproduce

From the Vexim repository root:

```sh
docker build -f benchmarks/vexim-tcu-h100/Dockerfile -t vexim-tcu-h100 .
docker run --rm --network none --user "$(id -u):$(id -g)" \
  --mount "type=bind,source=$PWD,target=/src" -w /src vexim-tcu-h100 \
  python3 benchmarks/vexim-tcu-h100/run.py --output build/vexim-tcu-h100
```

The runner emits the five requested modules as `.vex` source files and
compiles each with `veximc`. The default generated modules are included
under [rtl](rtl/). The integrated top is emitted from the same
Vexim block generators since the language describes one module per file
and lacks native instantiation. The test verifies every output byte and
the PMU counters while inserting stalls on memory requests and writes.
Yosys maps the standalone DUT for area and the serial timing wrapper for
place and route. nextpnr uses the ECP5-85F (CABGA381, speed grade 6), router2,
and seeds 2 through 6 at a 75 MHz target. Seed 1 was replaced by seed 6
after congestion stalled its routes. Seed 3 uses the wirelength fallback
(`--no-tmdriv`) after its timing-driven run stalled. The runner defaults to
the recorded settings. The wrapper exposes stimulus and
status for timing. Board-level DMA bandwidth is outside its scope.

Use `--phase generate|simulate|map|route|report` to rerun individual stages
against the same output directory. Use `--phase route --seed 4` to repeat
one long routing job and add `--untimed-placement` to force wirelength
placement for that retry. `benchmark_vs_h100.py OUTPUT` additionally
checks the required simulation cases and reads the mapped resources and
all five timing reports before emitting `report.md` and `results.json`.

## Interpreting the comparison

Counts and payloads come from Verilator. Times at the median routed
frequency and DMA bandwidth are estimates for that latency and stall model.
The 16× reuse column is the requested model multiplier. The 80B-transistor
projection uses the supplied primitive weights and a fixed 1.83 GHz for
all replicas. In addition to the active-cycle estimate, the report gives
a useful-MAC-slots estimate and a version capped by one shared 3.35 TB/s
HBM supply. The proxy omits routing, I/O, control outside the DUT,
distributed LUTRAM cost as a separate category, and implementation
overheads. The H100 values are published-specification inputs and
user-supplied assumptions. GPU timing, H100 batch-one utilization and
silicon power were outside the experiment.

## Results

| ECP5-85F | Standalone synthesis | Routing wrapper synthesis |
|---|---:|---:|
| LUT4 | 16,222 | 16,687 |
| TRELLIS_FF | 35,866 | 36,530 |
| MULT18X18D | 144 | 144 |
| DP16KD | 32 | 32 |

| Seed | Placement mode | Post-route Fmax (MHz) |
|---:|---|---:|
| 2 | timing-driven | 41.54 |
| 3 | wirelength fallback | 32.00 |
| 4 | timing-driven | 46.20 |
| 5 | timing-driven | 47.61 |
| 6 | timing-driven | 43.08 |

Median **43.08 MHz**, 0/5 seeds at 75 MHz.
The median seed's critical path took 23.21 ns including 12.98 ns of routing, from `dut.act_bank_1_0.0.0` to `dut.t219_TRELLIS_FF_Q_9`.
32 B/cycle combined bank interface peak **1.379 GB/s**. Theoretical INT8 peak **22.06 GOP/s**.

| Workload | Shape M×N×K | Checked results | Total cycles | Active cycles | Read bytes | Write bytes | Read beats during compute |
|---|---:|---:|---:|---:|---:|---:|---:|
| mlp | 128×128×128 | 16,384 | 40,510 | 23,552 | 262,144 | 16,384 | 16,352 |
| qkv | 512×512×64 | 262,144 | 323,647 | 188,416 | 2,097,152 | 262,144 | 131,040 |
| conv3x3 | 1024×64×576 | 65,536 | 728,127 | 423,936 | 4,718,592 | 65,536 | 294,880 |

| Workload | Time (ms, est.) | DMA GB/s (est.) | Reuse ×16 GB/s (model) | Active cycles | Useful MAC slots | Ops/byte | Throughput GOP/s | Interface ceiling GOP/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| mlp | 0.940 | 0.296 | 4.739 | 58.14% | 20.22% | 15.06 | 4.46 | 11.03 |
| qkv | 7.513 | 0.314 | 5.025 | 58.22% | 20.25% | 14.22 | 4.47 | 11.03 |
| conv3x3 | 16.902 | 0.283 | 4.529 | 58.22% | 20.25% | 15.78 | 4.47 | 11.03 |

In the median seed, the slow path starts at activation EBR and crosses
the bank-selection logic to an activation register. Another successful
seed reports a 24.07 ns path from the shared scale register through the
quantization DSP to a pipeline register, with about 19 ns in routing.
The stalls and wavefront fill/drain explain the gap between active-cycle
fraction and useful MAC-slot occupancy.

## Hypothetical iso-80B scenario at 1.83 GHz

| Metric | Vexim idealized replication | NVIDIA H100 SXM reference |
|---|---:|---:|
| Transistor equivalent of one TCU tile | 5,802,476 (FPGA-primitive proxy) | — |
| Base budget divided by tile proxy | 13,787 copies | 80 billion chip transistors |
| Dense INT8 peak (TOPS) | 12,917.87 | 1,979 |
| Aggregate internal SRAM peak (TB/s) | 807.37 | Unspecified |
| Peak ops/cycle per million transistors | 88.24 (proxy) | 13.52 |
| External shared HBM scenario (TB/s) | 3.35 assumed | 3.35 HBM3 |

| Vexim workload | Peak × active-cycle fraction (TOPS) | Peak × useful MAC slot fraction (TOPS) | With one shared 3.35 TB/s supply (TOPS) |
|---|---:|---:|---:|
| mlp | 7,510.28 | 2,612.27 | 50.45 |
| qkv | 7,520.33 | 2,615.77 | 47.64 |
| conv3x3 | 7,521.15 | 2,616.05 | 52.87 |

The FPGA interface ceiling uses 16 bytes per cycle per DMA direction and bounds throughput by the arithmetic peak. Throughput uses the accepted traffic in the memory model. H100 INT8 15–35% utilization is a user-supplied sensitivity scenario, equivalent to 296.85–692.65 TOPS at the dense peak. The H100 spec also quotes 3,958 INT8 TOPS with structured sparsity.

The FPGA transistor proxy excludes routing, I/O, controllers outside the DUT, clock distribution, and physical-design overhead. Replication assumes an independent workload for each tile. Batch=1 and shared memory can prevent that scaling. The figures express a mathematical scenario. A 4 nm implementation would require separate validation.

[NVIDIA H100 reference](https://www.nvidia.com/en-us/data-center/h100/) · [NVIDIA Hopper architecture](https://developer.nvidia.com/blog/nvidia-hopper-architecture-in-depth/)
