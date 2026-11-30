"""Set RouterConfiguration::BATCHSIZE in the pinned OpenROAD build.

Equivalent source change in drt/src/drt-global.h:
    int BATCHSIZE = 32;  // default 1024

The executable is copied. For this exact x86-64 build, the constructor at
0x2e6cde5 loads the four words MAX_THREADS, BATCHSIZE, BATCHSIZETA and
MTSAFEDIST from rodata address 0x137b990. The ELF segment starts at
0x200000, so the second word is at file offset 0x117b994.
"""
import argparse
import hashlib
from pathlib import Path
import shutil
import struct


ORIGINAL_SHA256 = "a60f129e24d6537373ce22ce909161acdc7d64243f219bb03467ed6a5493ef6f"
CONFIG_OFFSET = 0x117B990
ORIGINAL_CONFIG = (1, 1024, 8, 2000)


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--batch-size", type=int, default=32)
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 1024:
        parser.error("batch size must be in 1..1024")
    if args.output.resolve() == args.original.resolve() or args.output.exists():
        parser.error("use a new output path so the original tool stays intact")
    if sha256(args.original) != ORIGINAL_SHA256:
        parser.error("OpenROAD hash differs from the pinned build. Apply the equivalent source change and rebuild.")
    with args.original.open("rb") as source:
        source.seek(CONFIG_OFFSET)
        if struct.unpack("<4I", source.read(16)) != ORIGINAL_CONFIG:
            parser.error("the pinned constructor fields differ")
    shutil.copy2(args.original, args.output)
    with args.output.open("r+b") as destination:
        destination.seek(CONFIG_OFFSET + 4)
        destination.write(struct.pack("<I", args.batch_size))
    print(f"OpenROAD detail-route batch {args.batch_size}, SHA-256 {sha256(args.output)}")


if __name__ == "__main__":
    main()
