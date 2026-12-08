#!/bin/sh
# Host-side network for a Firecracker guest: one TAP device plus NAT.
# Only the "prepare" VM (dependency download) needs it; measurement VMs get no NIC.
# The rules follow Firecracker's getting-started guide (nftables).
#
#   sudo sh microvm/fc-net.sh up      # before `evc0.microvm prepare`
#   sudo sh microvm/fc-net.sh down    # afterwards
set -eu

TAP_DEV=${EVC0_TAP:-tap0}
TAP_IP=172.16.0.1
GUEST_IP=172.16.0.2
MASK_SHORT=/30
OWNER=${SUDO_UID:-$(id -u)}

case "${1:-}" in
up)
    ip link del "$TAP_DEV" 2>/dev/null || true
    ip tuntap add dev "$TAP_DEV" mode tap user "$OWNER"
    ip addr add "${TAP_IP}${MASK_SHORT}" dev "$TAP_DEV"
    ip link set dev "$TAP_DEV" up
    echo 1 > /proc/sys/net/ipv4/ip_forward
    HOST_IFACE=$(ip route list default | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}')
    nft delete table firecracker 2>/dev/null || true
    nft add table firecracker
    nft "add chain firecracker postrouting { type nat hook postrouting priority srcnat; policy accept; }"
    nft add rule firecracker postrouting ip saddr "$GUEST_IP" oifname "$HOST_IFACE" counter masquerade
    if ! nft list chain ip filter FORWARD >/dev/null 2>&1; then
        nft add table ip filter
        nft "add chain ip filter FORWARD { type filter hook forward priority filter; policy drop; }"
    fi
    nft add rule ip filter FORWARD iifname "$TAP_DEV" oifname "$HOST_IFACE" accept comment \"firecracker\"
    nft add rule ip filter FORWARD iifname "$HOST_IFACE" oifname "$TAP_DEV" accept comment \"firecracker\"
    # Only replies to connections the guest opened may reach it.
    nft "add chain firecracker forward { type filter hook forward priority filter; policy accept; }"
    nft add rule firecracker forward oifname "$TAP_DEV" ct state established,related accept
    nft add rule firecracker forward oifname "$TAP_DEV" drop
    echo "$TAP_DEV up: guest $GUEST_IP -> $TAP_IP -> $HOST_IFACE (NAT)"
    ;;
down)
    ip link del "$TAP_DEV" 2>/dev/null || true
    nft delete table firecracker 2>/dev/null || true
    nft -a list chain ip filter FORWARD 2>/dev/null | awk '/comment "firecracker"/ {print $NF}' \
        | xargs -r -n1 nft delete rule ip filter FORWARD handle
    echo "$TAP_DEV removed"
    ;;
*)
    echo "usage: sudo sh $0 up|down"; exit 2 ;;
esac
