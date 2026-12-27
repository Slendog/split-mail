#!/bin/bash
# Brings up the tunnel and forwards only the listed TCP ports. IP forwarding is off, so nothing else can pass.
#   WG_ADDRESS      our tunnel address          WG_PEER_ADDRESS     the only address the peer may use
#   WG_PUBLIC_PEER  the peer's public key       WG_ENDPOINT         peer host:port; set on the LAN, which dials out
#   WG_PORT         UDP port; set on the VPS    FORWARDS            "listen-address:port>target:port ..."
#   SSH_KEY         yes = also keep an SSH key for the account commands (LAN only)
set -euo pipefail
umask 077
KEYS=/keys

[[ $(cat /proc/sys/net/ipv4/ip_forward) == 0 ]] || { echo "gateway: ip_forward must be 0" >&2; exit 1; }
[[ -s $KEYS/private ]] || { wg genkey > $KEYS/private.new; mv $KEYS/private.new $KEYS/private; }
echo "gateway: our WireGuard public key: $(wg pubkey < $KEYS/private)"
if [[ ${SSH_KEY:-} == yes ]]; then
  [[ -s $KEYS/ssh ]] || ssh-keygen -q -t ed25519 -N '' -C split-mail-accounts -f $KEYS/ssh
  echo "gateway: our SSH public key: $(cat $KEYS/ssh.pub)"
fi
if [[ -z ${WG_PUBLIC_PEER:-} ]]; then
  echo "gateway: set WG_PUBLIC_PEER in .env to the other side's public key, then run: docker compose up -d"
  exec sleep infinity
fi

ip link add wg0 type wireguard || { echo "gateway: no WireGuard in the kernel; on the host run: modprobe wireguard" >&2; sleep 10; exit 1; }
wg set wg0 private-key $KEYS/private ${WG_PORT:+listen-port "$WG_PORT"} \
  peer "$WG_PUBLIC_PEER" allowed-ips "$WG_PEER_ADDRESS/32" ${WG_ENDPOINT:+endpoint "$WG_ENDPOINT" persistent-keepalive 25}
ip address add "$WG_ADDRESS" peer "$WG_PEER_ADDRESS" dev wg0
ip link set wg0 mtu 1420 up

for forward in $FORWARDS; do
  listen=${forward%%>*} target=${forward#*>}
  echo "gateway: $listen -> $target"
  socat "TCP-LISTEN:${listen##*:},bind=${listen%:*},reuseaddr,fork,max-children=200,keepalive,keepidle=60,keepintvl=20,keepcnt=3" \
    "TCP:$target,connect-timeout=2,keepalive,keepidle=60,keepintvl=20,keepcnt=3" &
done
trap 'kill $(jobs -p) 2>/dev/null; exit 0' TERM INT
wait -n  # if any forward stops, exit; Docker restarts the container
exit 1
