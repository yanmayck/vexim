#!/bin/sh
set -eu

media=${1:?usage: run.sh INSTALLER_ISO STATE_DIRECTORY [serial|vnc]}
state=${2:?usage: run.sh INSTALLER_ISO STATE_DIRECTORY [serial|vnc]}
display=${3:-serial}
test -r "$media"
mkdir -p "$state/tpm"
firmware=/usr/share/AAVMF
if [ ! -e "$state/vars.fd" ]; then
    cp "$firmware/AAVMF_VARS.ms.fd" "$state/vars.fd"
fi
if [ ! -e "$state/system.qcow2" ]; then
    qemu-img create -q -f qcow2 "$state/system.qcow2" 80G
fi

runtime=$(mktemp -d)
swtpm socket --tpm2 --tpmstate "dir=$state/tpm" --ctrl "type=unixio,path=$runtime/tpm.sock" &
tpm_pid=$!
trap 'kill "$tpm_pid" 2>/dev/null || true; wait "$tpm_pid" 2>/dev/null || true; rm -rf "$runtime"' EXIT
for attempt in 1 2 3 4 5; do
    test ! -S "$runtime/tpm.sock" || break
    kill -0 "$tpm_pid"
    sleep 1
done
test -S "$runtime/tpm.sock"

set -- -M virt,acpi=on -cpu max -accel tcg,thread=multi -smp 4 -m 6144 \
    -drive "if=pflash,format=raw,unit=0,readonly=on,file=$firmware/AAVMF_CODE.ms.fd" \
    -drive "if=pflash,format=raw,unit=1,file=$state/vars.fd" \
    -chardev "socket,id=chrtpm,path=$runtime/tpm.sock" \
    -tpmdev emulator,id=tpm0,chardev=chrtpm -device tpm-tis-device,tpmdev=tpm0 \
    -drive "if=none,format=qcow2,id=system,file=$state/system.qcow2" \
    -device nvme,drive=system,serial=VEXIM-REF,bootindex=2 \
    -drive "if=none,format=raw,media=cdrom,readonly=on,id=iso,file=$media" \
    -device qemu-xhci -device usb-storage,drive=iso,bootindex=1 \
    -nic none -monitor none
case "$display" in
    serial) set -- "$@" -display none -serial stdio ;;
    vnc) set -- "$@" -vnc "unix:$state/vnc.sock" -serial "file:$state/serial.log" \
             -qmp "unix:$state/qmp.sock,server=on,wait=off" \
             -device ramfb -device usb-kbd -device usb-tablet ;;
    *) echo "Invalid display mode: $display" >&2; exit 2 ;;
esac
qemu-system-aarch64 "$@"
