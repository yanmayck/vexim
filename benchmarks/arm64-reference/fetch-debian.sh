#!/bin/sh
set -eu

destination=${1:?usage: fetch-debian.sh OUTPUT [iso|netboot]}
mode=${2:-iso}
keyring=${DEBIAN_ARCHIVE_KEYRING:-/usr/share/keyrings/debian-archive-keyring.gpg}
base=https://deb.debian.org/debian/dists/trixie
path=main/installer-arm64/current/images

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
curl -fsSL "$base/InRelease" -o "$work/InRelease"
sqv --keyring "$keyring" --output "$work/Release" --cleartext "$work/InRelease"
curl -fsSL "$base/$path/SHA256SUMS" -o "$work/SHA256SUMS"
(
    cd "$work"
    awk -v path="$path/SHA256SUMS" 'NF == 3 && length($1) == 64 && $3 == path { print $1 "  SHA256SUMS" }' Release |
        sha256sum -c -
)

fetch() {
    relative=$1
    name=${relative##*/}
    curl -fsSL "$base/$path/$relative" -o "$work/$name"
    (
        cd "$work"
        awk -v file="./$relative" '$2 == file { print $1 "  " substr($2, match($2, /[^/]+$/)) }' SHA256SUMS |
            sha256sum -c -
    )
}

case "$mode" in
    iso)
        fetch netboot/mini.iso
        mv "$work/mini.iso" "$destination"
        ;;
    netboot)
        fetch netboot/debian-installer/arm64/linux
        fetch netboot/debian-installer/arm64/initrd.gz
        mkdir -p "$destination"
        mv "$work/linux" "$work/initrd.gz" "$destination/"
        ;;
    *) echo "Invalid download mode: $mode" >&2; exit 2 ;;
esac
