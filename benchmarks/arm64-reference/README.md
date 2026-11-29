# ARM64 operating-system reference platform

This experiment has two independent deliverables. QEMU provides an AArch64
reference platform for operating-system boot, and Vexim provides a verified
descriptor decoder for the first segment of a hardware MMU. The virtual CPU
in the guest is QEMU's implementation. The RTL is exercised separately.

Arm publishes AArch64 architectural documentation. The ISA and commercial
Cortex implementations have separate licensing terms. QEMU and EDK II are
open-source implementations of emulation and firmware, respectively.
See the [Arm Architecture Reference Manual](https://developer.arm.com/documentation/ddi0487/latest/)
and [Arm licensing](https://www.arm.com/products/licensing).

## Launch an installer

The virtual machine uses AArch64 TCG, UEFI with the package's Microsoft-key
variable template, ACPI, a software TPM 2.0, and a virtual NVMe drive. Build
the image, then fetch Debian's ARM64 installer using the Debian archive
keyring, curl and Sequoia's `sqv` signature verifier:

```sh
docker build -t vexim-arm64-reference benchmarks/arm64-reference
mkdir -p build/arm64-reference
sh benchmarks/arm64-reference/fetch-debian.sh build/arm64-reference/debian-arm64.iso
docker run --rm -i --network none --user "$(id -u):$(id -g)" \
  --mount "type=bind,source=$PWD,target=/src" -w /src vexim-arm64-reference \
  sh benchmarks/arm64-reference/run.sh \
  build/arm64-reference/debian-arm64.iso build/arm64-reference/debian-guest
```

For Windows, obtain the [official Windows 11 ARM64 ISO](https://www.microsoft.com/en-us/software-download/windows11arm64),
verify it against Microsoft's published checksum, and place it at
`build/arm64-reference/windows11-arm64.iso`. Use the same Docker command
with the following arguments, maintaining separate firmware settings and disk:

```sh
sh benchmarks/arm64-reference/run.sh build/arm64-reference/windows11-arm64.iso \
  build/arm64-reference/windows-guest vnc
```

In VNC mode the guest exposes `vnc.sock` and a QMP control socket inside the
state directory. Open the local Unix VNC socket with a viewer that supports
Unix sockets. There is no guest network. An x86 machine emulates ARM64 in
software, so boot times do not measure native ARM64 performance. The official
Microsoft media endpoint returned HTTP 403 from the tested environment.
Windows installation, device drivers, and reaching the desktop remain unverified.

The verified Debian ISO reached its GRUB installer menu through UEFI and VNC.
GRUB printed Secure Boot policy messages, and the end-to-end UEFI disk path
was only verified through that menu. A separate direct boot reached Debian's
`/init` with the ARM64 kernel and initrd verified against the signed archive:

```sh
sh benchmarks/arm64-reference/fetch-debian.sh build/arm64-reference/netboot netboot
docker run --rm --network none --user "$(id -u):$(id -g)" \
  --mount "type=bind,source=$PWD,target=/src" -w /src/build/arm64-reference/netboot \
  vexim-arm64-reference qemu-system-aarch64 -M virt -cpu max -accel tcg,thread=multi \
  -smp 4 -m 2048 -display none -monitor none -serial stdio -nic none \
  -kernel linux -initrd initrd.gz -append 'console=ttyAMA0 earlycon=pl011,0x09000000'
```

## Validate the Vexim address walk

The decoder handles the address fields of AArch64 4 KiB stage-1 descriptors
with 48-bit addresses. The walker reads an L0–L3 chain, supports 1 GiB,
2 MiB and 4 KiB leaves, and reports invalid descriptors, a clear access flag,
and memory bus errors. Requests and responses tolerate stalls. Permission and
system register semantics, TLB, memory attributes, and integration with a CPU
fall outside this block. The tests assume canonical virtual addresses and
well-formed descriptor address fields.

```sh
cargo build --locked
mkdir -p build/arm64-reference
target/debug/veximc build benchmarks/arm64-reference/descriptor.vxm \
  -o build/arm64-reference/descriptor.sv
iverilog -g2012 -s descriptor_tb -o build/arm64-reference/descriptor.sim \
  build/arm64-reference/descriptor.sv benchmarks/arm64-reference/descriptor_tb.sv
vvp build/arm64-reference/descriptor.sim
iverilog -g2012 -s walk_tb -o build/arm64-reference/walk.sim \
  build/arm64-reference/descriptor.sv benchmarks/arm64-reference/walk.sv \
  benchmarks/arm64-reference/walk_tb.sv
vvp build/arm64-reference/walk.sim
yosys -Q -p 'read_verilog -sv build/arm64-reference/descriptor.sv benchmarks/arm64-reference/walk.sv; synth_ice40 -top arm64_walk; check -assert; stat'
```

The 1,024 decoder cases and the directed walk tests passed. The integrated
walker mapped to 112 LUT4s in iCE40 synthesis.
