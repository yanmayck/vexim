# Multicycle RV32 slice-width exploration

One core executes the seven-instruction RV32 demo profile (LUI, ADDI, ADD, SUB,
BEQ, LW, SW) with interchangeable 2-, 4-, and 8-bit datapaths. Vexim emits the
datapath and synchronous register memory. The SystemVerilog controller sequences
register reads, arithmetic, memory transactions, and writeback.

The register bank addresses each word slice by register number and slice index.
It reads both source registers through one synchronous read port, in sequence.
Reset clears a validity bitmap, so reads of unwritten registers and x0 return
zero while the underlying block RAM retains its contents. The same adder
computes arithmetic results, branch comparisons and targets, load/store
addresses, and the sequential PC. The instruction and data interfaces accept
one transaction on each rising edge with both valid and ready high. The core
reports an illegal instruction or misaligned word access or taken branch once,
then halts until reset.

## Measured results

All three variants completed the same 114-instruction workload and met
the 12 MHz target in all five routing seeds.

| Slice | LUT4 | FF | RAM4K | Cycles | Median routed Fmax | Time at 12 MHz |
|---|---:|---:|---:|---:|---:|---:|
| 2 bits | 465 | 322 | 1 | 11,500 | 24.41 MHz | 958.33 µs |
| 4 bits | 497 | 324 | 1 | 6,284 | 23.74 MHz | 523.67 µs |
| 8 bits | 474 | 330 | 1 | 3,676 | 20.84 MHz | 306.33 µs |

The 8-bit core wins with the default RAM budget. The 2-bit core uses
fewer LUT4s and flip-flops. The 4-bit core uses fewer flip-flops than
the 8-bit core, with intermediate workload latency.

## Reproduce

With Icarus, Yosys, and nextpnr-ice40 on PATH, run from the repository root:

```sh
cargo build --locked
python3 benchmarks/rv32-multicycle/run.py \
  --compiler target/debug/veximc --output build/rv32-multicycle
```

With Docker, use the pinned benchmark image and the host-built compiler:

```sh
docker build -f benchmarks/Dockerfile -t vexim-benchmarks .
docker run --rm --network none --user "$(id -u):$(id -g)" \
  --mount "type=bind,source=$PWD,target=/src" -w /src vexim-benchmarks \
  python3 benchmarks/rv32-multicycle/run.py \
  --compiler target/debug/veximc --output build/rv32-multicycle
```

Use a Linux compiler binary compatible with the image. Add `--simulate-only`
to run just the differential checks. Each variant must match the existing
RV32 reference at instruction retirement and on data bus transactions.
The same deterministic software workload, wait-state sequence, and directed
fault cases run for all widths.

The runner counts LUT4s, flip-flops, and RAM4K in standalone synthesis. It then
routes a common serial timing wrapper on the iCE40 UP5K/SG48 with iCEBreaker
pin assignments and seeds 1–5. The timing wrapper provides controllable inputs
and observable outputs. The software workload runs in simulation. Reported
times derive from cycle counts and either the 12 MHz board oscillator or the
median routed Fmax estimate.

The JSON report includes individual seeds, the Pareto frontier for LUT4s,
flip-flops, RAM4K, and time at median Fmax, and the selected width and its
elaborated RTL path. Selection finds the fastest workload at 12 MHz among
variants that meet timing in all five seeds and obey the RAM budget
(`--max-ram4k`, default 1) and optional `--max-lut4` budget. Time at median Fmax
breaks ties. An infeasible budget produces a null selection. The experiment
covers the educational profile and post-route estimates for the wrapper.
