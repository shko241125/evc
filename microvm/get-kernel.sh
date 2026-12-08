#!/bin/sh
# Download the guest kernel that Firecracker's own CI uses (uncompressed vmlinux).
# The lookup is the one from Firecracker's getting-started guide:
# https://github.com/firecracker-microvm/firecracker/blob/main/docs/getting-started.md
#
#   sh microvm/get-kernel.sh
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${EVC0_VM_DIR:-$HERE/images}
ARCH=$(uname -m)
S3="https://s3.amazonaws.com/spec.ccfc.min"
mkdir -p "$OUT"

PREFIX=$(curl -fsSL "$S3?list-type=2&prefix=firecracker-ci/&delimiter=/" \
    | grep -oP "(?<=<Prefix>)firecracker-ci/[0-9]{8}-[^/]+/(?=</Prefix>)" | sort | tail -1)
KEY=$(curl -fsSL "$S3?list-type=2&prefix=${PREFIX}${ARCH}/vmlinux-" \
    | grep -oP "(?<=<Key>)(${PREFIX}${ARCH}/vmlinux-[0-9]+\.[0-9]+\.[0-9]{1,3})(?=</Key>)" | sort -V | tail -1)
[ -n "$KEY" ] || { echo "could not find a kernel in the Firecracker CI bucket"; exit 1; }

curl -fsSL -o "$OUT/vmlinux" "$S3/$KEY"
echo "$KEY" > "$OUT/vmlinux.source"
echo "downloaded $KEY -> $OUT/vmlinux ($(du -h "$OUT/vmlinux" | cut -f1))"
