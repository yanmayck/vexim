# Heterogeneous RV32I sensor companion SoC

The [operand-isolated three-stage RV32I core](../processor-mobile/README.md)
runs freestanding firmware and controls a streaming sensor accelerator.
The accelerator reads a frame from the same byte-enabled SRAM used by the CPU.
A Vexim-generated pipeline keeps a rolling 32-sample sum, compares it with
a signed threshold, and updates a 32-bit digest. It accepts signed 10-bit
samples with one beat per cycle once its pipeline is filled. The storage
reads a history entry at sample acceptance and writes that entry one cycle
later. Accepted beats advance the history pointer. Bubbles and successive
frames preserve correct history semantics.

The sensor DMA gives the CPU priority at the shared SRAM port. CPU reads
and writes continue at their original fixed latency. A DMA read waits until
the CPU leaves the port available. A registered bus response distinguishes
a CPU SRAM load from a memory-mapped register load. The workload keeps its
input frame read-only while DMA is in progress.

## Device interface

The firmware controls these registers using aligned full-word accesses to
base address `0x20000000`. The SoC exposes 2 KiB each of instruction ROM and data
SRAM, with SRAM at `0x10000000`.

| Offset | Access | Purpose |
|---|---|---|
| `0x00` | Write | Start benchmark window |
| `0x04` | Write | Finish benchmark and report checksum |
| `0x10` | Write | Frame source address |
| `0x14` | Write | Frame length in 32-bit words, 1–256 |
| `0x18` | Write | Start a valid frame with bit 0 set |
| `0x18` | Read | Busy bit 0, finished bit 1, invalid command bit 2 |
| `0x1c` | Read | Last frame digest, valid when finished |

The DMA rejects unaligned addresses, invalid lengths and bursts crossing the
SRAM boundary. The CPU configures a frame only while the engine is idle.

## Verification and comparison

- An independent simulation recalculates each sensor window directly.
  A dedicated testbench verifies eight frames across lengths 1, 2, 3, 31,
  32, 33 and 256, with stream gaps, consecutive frames, signed values and
  threshold edges.
- Two firmware workloads use the same deterministic 256-sample frame.
  The filter workload computes the window digest alone. The overlap workload
  also computes a CPU digest over the same frame. The software control
  performs both kernels sequentially. The offload firmware runs the CPU
  digest during the accelerator operation.
- Both workloads check results against Python and compare the CPU-only SoC
  with a DMA-equipped variant sharing the same CPU and SRAM design. The
  testbench checks each returned DMA word, all 256 sequential read addresses,
  the tail beat, and CPU-priority contention. Three directed invalid commands
  exercise address alignment, length and SRAM range before the measurement
  window.
- Both timing paths exclude input generation and include MMIO setup,
  polling or CPU work, and completion reporting. FPGA latencies are cycle
  estimates from RTL and post-route Fmax, using iCEBreaker UP5K/SG48 with
  common pins and timing constraints. Native elapsed time uses five samples
  of 10,000 executions of the same C kernels and pre-generated input on one
  thread of the cloud AMD EPYC 9V74.
- Retired CPU instructions and completion time can inform power studies.
  This experiment measures neither board power nor the energy per frame of
  a handset application processor. It targets embedded sensor work in a
  companion SoC and exercises bare-metal firmware.

## Results

| Workload | CPU / offload cycles | CPU / offload retirements | Speedup at 12 MHz | CPU / offload estimated time at median Fmax | EPYC median |
|---|---:|---:|---:|---:|---:|
| Rolling filter | 4,161 / 289 | 2,946 / 149 | 14.40× | 315.67 / 22.59 µs | 0.248 µs |
| Filter and auxiliary digest | 6,724 / 2,599 | 4,743 / 1,824 | 2.59× | 510.12 / 203.12 µs | 0.399 µs |

The testbench verified all 256 granted DMA reads for each workload. The
overlap workload paused the DMA for 29 CPU accesses to the shared SRAM.
Each offload run rejected three invalid frames before timing began.
Both firmware variants with DMA also produced the same full checksum,
cycle count and CPU retirement count in a second simulation of the
synthesized iCE40 primitives.

| Complete SoC | CPU only | DMA and sensor pipeline |
|---|---:|---:|
| LUT4 | 1,334 | 1,664 |
| Flip-flops | 286 | 538 |
| RAM4K | 12 | 13 |
| Median routed Fmax | 13.18 MHz | 12.80 MHz |
| Seeds meeting 12 MHz per workload | 3/3 | 3/3 |

The additional RAM block stores the sensor history. The offload prototype
takes fewer cycles, with about 25% higher total logic area by LUT4 count
and about 3% lower median routed Fmax. The native server core was faster
on both warmed kernels.

## Reproduce

From the Vexim root, use Rust, Python 3.10 or later, GCC, a RISC-V cross
compiler, Icarus Verilog, Yosys, and nextpnr-ice40.

```sh
cargo build --locked
python3 benchmarks/processor-mobile-next/run.py --compiler target/debug/veximc \
  --output build/processor-mobile-next
```

With the existing benchmark images, the equivalent Docker command is:

```sh
docker run --rm --network none --user "$(id -u):$(id -g)" \
  --mount "type=bind,source=$PWD,target=/src" -w /src vexim-riscv-tools \
  python3 benchmarks/processor-mobile-next/run.py --compiler target/debug/veximc \
  --output build/processor-mobile-next
```

The [RV32I benchmark](../rv32-pipeline/README.md) documents building the
tool images. Add `--simulate-only` for functional verification without
synthesis and routing. By default, the run maps the complete SoC and routes
three seeds per workload and variant. It saves firmware, RTL, logs, per-seed
reports and `build/processor-mobile-next/results.json`.

To repeat the primitive-level simulations after building the RTL, run
the following from the repository root with Yosys and Icarus on the path.
Set `YOSYS_ICE40_CELLS` if the Yosys cell library is installed elsewhere.

```sh
repo=$PWD
cells=${YOSYS_ICE40_CELLS:-/usr/share/yosys/ice40/cells_sim.v}
(
  set -eu
  for workload in filter overlap; do
    cd "$repo/build/processor-mobile-next/$workload/offload"
    yosys -Q -p 'read_verilog -sv alu.sv regfile.sv core.sv window.sv sensor_dma.sv soc.sv; synth_ice40 -top mobile_sensor_soc; check -assert; write_verilog -noattr -noexpr mapped-rtl.sv'
    iverilog -g2012 -s mapped_tb -o mapped.sim "$cells" mapped-rtl.sv \
      "$repo/benchmarks/processor-mobile-next/mapped_tb.sv"
    vvp mapped.sim > mapped-simulation.log
    want=$(awk '/^RESULT /{print $2, $3, $4}' simulation.log)
    got=$(awk '/^MAPPED /{print $2, $3, $4}' mapped-simulation.log)
    test -n "$want" && test "$want" = "$got"
  done
)
```
