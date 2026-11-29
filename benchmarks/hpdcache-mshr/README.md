# Vexim lookup in the CVA6 HPDcache miss table

## Starting point

- **CVA6** is the first integration target. Its 64-bit performance profile
  uses Sv39 and HPDcache, and its documentation describes Linux boot on
  supported FPGA boards. The project provides a smaller integration step
  than modifying a high-performance core and its memory system together.
  [Pinned CVA6 profile](https://github.com/openhwgroup/cva6/blob/17e2ce1a1edbcf5f5d057b0cf108bdc19e998fbd/config/target/profile_perf64_axi/rtl_cfg_pkg.sv)
  · [Linux flow](https://github.com/openhwgroup/cva6/blob/17e2ce1a1edbcf5f5d057b0cf108bdc19e998fbd/tutorials/software/linux.md)
- **XiangShan** is the longer-term performance reference. It has an open
  high-performance RISC-V implementation and a differential simulation flow.
  The initial work here targets HPDcache's existing integration with CVA6.
  [Pinned XiangShan documentation](https://github.com/OpenXiangShan/XiangShan/tree/120f25407b34454154b8ef8a5605784ceac908b0)

The CVA6 snapshot pins HPDcache revision
`40d2897eda70644df2eb857efd9fa573eaacafab`. The benchmark checks the upstream
archive SHA-256 before extraction. It creates a modified MSHR in the output
directory using the [Vexim line matcher](probe.vxm), while the original
is instantiated alongside it in simulation. The generated module preserves
lookup timing, capacity, allocation policy and refill metadata. It supports
the tested 56-bit physical address profiles, with a 64-bit matcher port
zero-extended from the cache-line address.

## Results

The full patched HPDcache RTL elaborated with the upstream Verilator wrapper
and default wrapper configuration. The directed simulations compare the two
MSHR implementations cycle by cycle and check every accepted allocation and
refill against expected data. They run 256 misses for each workload and
configuration, with modeled return latencies of 24–32 cycles after allocation
and arbitration in the testbench. They exercise hit detection for an already
pending line and check a different cache set sharing the same MSHR bank.
The 8×2 configuration uses the data MSHR geometry of `profile_perf64_axi`
and exercises the behavioral SRAM model. The single-bank variants exercise
the register-bank implementation.

| MSHR geometry | Dependent misses | Independent, spread across banks | Independent, one hot bank |
|---|---:|---:|---:|
| 1 bank × 1 way | 7,935 cycles | 7,935 cycles | 7,935 cycles |
| 1 bank × 4 ways | 7,935 cycles | 2,143 cycles | 2,143 cycles |
| 8 banks × 2 ways | 7,935 cycles | 1,298 cycles | 3,975 cycles |

Both RTL implementations produce identical results within each profile.
The speed difference comes from capacity and bank distribution. The
52-bit isolated matcher was proven equivalent over binary inputs by Yosys
SAT and maps to 63 iCE40 LUT4s in both versions. This is a component area
measurement and a modeled miss-traffic result. Cache-level performance,
frequency after routing, CPU frame time and Linux boot remain to be measured.

## Reproduce

With Rust, Python 3.12+, Verilator 5.020 or newer, Yosys, Make and a C++
compiler available, run from the Vexim checkout:

```sh
cargo build --locked
mkdir -p build/hpdcache-source
curl -fsSL \
  https://codeload.github.com/openhwgroup/cv-hpdcache/tar.gz/40d2897eda70644df2eb857efd9fa573eaacafab \
  -o build/hpdcache-source/source.tar.gz
python3 benchmarks/hpdcache-mshr/run.py \
  --compiler target/debug/veximc --archive build/hpdcache-source/source.tar.gz \
  --output build/hpdcache-mshr
```

The runner saves the original source, the Vexim-generated probe, the patched
MSHR with its upstream module name, simulation and tool logs, and
`results.json`. In this workspace the HDL commands were run in the prepared
`rtl-forge:dev` Docker image with the Vexim checkout mounted and networking disabled.

## Integration plan

1. Run the upstream full-cache scoreboard with the patched MSHR and
   cycle-aligned controls, including concurrent reads, writebacks and flushes.
2. Run the same patched module in the CVA6 system. Require a repeatable boot
   with the supported Linux FPGA flow before drawing system-level conclusions.
3. Measure dependent pointer-chasing, parallel gather reads and a CPU-limited
   game or engine trace. Record completion time, tail latency, memory traffic,
   and area at the same clock constraint. Explore bank mapping after capturing
   contention from actual workloads.
4. Use a machine running the game as a separate performance and compatibility
   reference. Comparing frame times requires a supported executable,
   operating system and GPU stack.
