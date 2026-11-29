# Indexed sparse INT8 GEMV accelerator

This FPGA prototype computes one 64-element vector against eight output
channels. Eight Vexim integer pipelines share one activation RAM read.
The control shell accepts an indexed weight group for all eight channels
every cycle. A host can omit a group when all eight weights are zero. The
activation index travels with each group, so the hardware can use the same
activation bank for dense and compact streams and does not scan the omitted
groups. A control-only final token completes an empty tile.

## Interface

All transfers occur at a rising edge with valid and ready asserted. Load
the activation entries to be read before starting a tile. The host and
accelerator use two's-complement signed INT8 data. Weight channel zero is
the low byte of `step_weights`, and result channel zero is the low word of
`result`.

- `load_valid` writes one activation at `load_index`. It has priority over
  start when both are offered while idle. Activation RAM retains contents
  across reset.
- `start_valid` begins a tile and clears all accumulators.
- `step_valid` transfers one record. `step_use` selects a multiply-accumulate
  record. Mark the final record with `step_last`. A tile may supply up to
  **64 multiply-accumulate records**. The caller is responsible for this
  limit and for emitting the weighted terms of its matrix. A compact
  stream must omit only zero groups. A valid empty tile uses one record
  with `step_use=0` and `step_last=1`.
- Once `result_valid` is asserted, the result remains stable until
  `result_ready` is asserted. Reset aborts the current tile. A new tile or
  activation write may begin after the previous output is consumed.

The default 22-bit accumulator is exact over the valid transaction domain.
One signed INT8 product lies in [-16,256, 16,384]. A tile sum lies in
[-1,040,384, 1,048,576], so 21 signed bits would fail at the upper bound.
The result is sign-extended to the same INT32 output as the 32-bit control.
A directed test reaches that upper bound in every lane.

## Results

Both accumulator widths passed the Python integer oracle against 61 tiles
and 488 output words. That covers both stream formats, signed extremes,
seeded sparsity, source bubbles, output backpressure and reset during a tile.
The 22-bit post-synthesis netlist also passed all 61 tiles in Verilator
using the Yosys iCE40 primitive simulation models.

Yosys 0.33 performs standalone iCE40 synthesis with DSP mapping.
nextpnr-ice40 0.6 places and routes a four-pin timing harness on the iCEBreaker
UP5K/SG48 with seeds 1–5. The two variants use the same constraints.

| Physical accumulator | Standalone LUT4 | Standalone FF | DSP | RAM4K | Routed median Fmax |
|---|---:|---:|---:|---:|---:|
| 32 bits | 273 | 457 | 8 | 1 | 51.91 MHz |
| 22 bits | **193** | **377** | 8 | 1 | **52.34 MHz** |

The 22-bit variant uses 29% fewer LUT4s and 18% fewer flip-flops.
The FPGA estimates below use the 22-bit variant and the median routed
frequency. Values are rounded to whole nanoseconds for the FPGA.

| Active groups | FPGA cycles, dense / compact | FPGA compute ns, dense / compact | EPYC compute ns, dense / compact |
|---|---:|---:|---:|
| 64/64 | 66 / 66 | 1,261 / 1,261 | 5.05 / 6.29 |
| 32/64 | 66 / 34 | 1,261 / 650 | 5.92 / 2.67 |
| 16/64 | 66 / 18 | 1,261 / 344 | 4.90 / 1.96 |
| 0/64 | 66 / 3 | 1,261 / 57 | 6.13 / 1.62 |

The FPGA figure counts cycles from the accepted start edge to the edge
asserting `result_valid`, with each already-prepared record delivered on
time over the parallel interface. It excludes host packing, external
transport, input loading and output consumption. Loading a full activation
vector through the local write port costs 64 additional cycles. With that
preload, the 16-group estimate goes from 344 to 1,567 ns.

The AMD EPYC 9V74 result is a real single-threaded hot-kernel measurement
using AVX-512 VNNI and the exact same input bytes. It excludes input packing,
and uses seven samples of repeated native kernel invocations. For this
small on-chip workload the EPYC is faster. FPGA time is an estimate from
simulation and routing. Board timing, off-chip bandwidth and power remain
unmeasured. The four-pin harness only measures routing timing. It is not
a transport for the benchmark data.

## Reproduction

From the Vexim checkout with Python, Icarus, Yosys and nextpnr-ice40:

```sh
cargo build --locked
python3 benchmarks/processor-ai/run.py --compiler target/debug/veximc \
  --output build/processor-ai
python3 benchmarks/processor-ai/run.py --compiler target/debug/veximc \
  --output build/processor-ai/full32 --acc-bits 32
```

For Docker, build the repository's `vexim-benchmarks` image and run the same
Python command with the checkout mounted as working directory:

```sh
docker build -f benchmarks/Dockerfile -t vexim-benchmarks .
docker run --rm --network none --user "$(id -u):$(id -g)" \
  --mount "type=bind,source=$PWD,target=/src" -w /src vexim-benchmarks \
  python3 benchmarks/processor-ai/run.py --compiler target/debug/veximc \
  --output build/processor-ai
```

The runner writes the emitted Vexim library, packed test vectors, exact
native fixtures, FPGA netlists, tool logs and `results.json`. Use
`--sim-only` for the functional checks without synthesis or routing.
To rerun the 22-bit checks on the mapped netlist, use a simulator build
environment with Verilator and a C++ compiler:

```sh
(
  cd build/processor-ai
  yosys -Q -p 'read_json ai_gemv.json; write_verilog -noattr ai_gemv-mapped.v'
  verilator --binary --timing -Wno-fatal -DNO_ICE40_DEFAULT_ASSIGNMENTS \
    --top-module tb -GCASES=30 --Mdir obj_mapped /usr/share/yosys/ice40/cells_sim.v \
    ai_gemv-mapped.v ../../benchmarks/processor-ai/tb.sv
  obj_mapped/Vtb
)
```

On an x86 host with AVX-512 VNNI and AVX-512 VL, run the native comparison:

```sh
python3 benchmarks/processor-ai/native/run.py --output build/processor-ai-native \
  build/processor-ai/{dense,half,quarter,empty}.bin
```
