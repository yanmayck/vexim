FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    qemu-system-arm qemu-efi-aarch64 qemu-utils swtpm \
    && rm -rf /var/lib/apt/lists/*
