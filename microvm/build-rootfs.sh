#!/bin/sh
# Build the guest root filesystem image for the evc microVM. Needs root (debootstrap).
#
#   sudo sh microvm/build-rootfs.sh
#
# Result: microvm/images/rootfs.ext4, an Ubuntu "minbase" userland with python3,
# git and uv, plus our init. It is mounted read-only in the guest, so one image
# serves every run and no run can change it.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${EVC0_VM_DIR:-$HERE/images}
SUITE=${SUITE:-noble}
MIRROR=${MIRROR:-http://archive.ubuntu.com/ubuntu}
STAGE=$OUT/rootfs.dir

command -v debootstrap >/dev/null || { echo "install debootstrap first (apt-get install debootstrap)"; exit 1; }
command -v uv >/dev/null || { echo "install uv first (https://docs.astral.sh/uv/)"; exit 1; }
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }

mkdir -p "$OUT"
if [ ! -x "$STAGE/usr/bin/python3" ]; then
    rm -rf "$STAGE"
    debootstrap --variant=minbase --include=python3,git,ca-certificates,iproute2,procps \
        "$SUITE" "$STAGE" "$MIRROR"
fi

install -m 755 "$HERE/guest/evc-init" "$STAGE/sbin/evc-init"
install -m 755 "$(command -v uv)" "$STAGE/usr/local/bin/uv"
ln -sf /run/resolv.conf "$STAGE/etc/resolv.conf"      # the rootfs is read-only; /run is a tmpfs
mkdir -p "$STAGE/work" "$STAGE/opt/evc0"
rm -rf "$STAGE"/var/cache/apt/archives/*.deb "$STAGE"/var/lib/apt/lists/*

SIZE_MB=$(( $(du -sm "$STAGE" | cut -f1) * 13 / 10 + 64 ))
rm -f "$OUT/rootfs.ext4"
truncate -s "${SIZE_MB}M" "$OUT/rootfs.ext4"
mkfs.ext4 -q -F -L evc-root -d "$STAGE" "$OUT/rootfs.ext4"
echo "built $OUT/rootfs.ext4 (${SIZE_MB} MiB)"
