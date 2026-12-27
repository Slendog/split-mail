# Shared by the LAN account scripts. The LAN is the master for passwords: it changes the VPS first, then itself.
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$REPO/private"
die() { echo "error: $*" >&2; exit 1; }
setting() { local v=${!1:-}; [[ -n $v ]] || v=$(sed -n "s/^$1=//p" .env 2>/dev/null | tail -1); echo "$v"; }

check_address() {
  [[ $1 =~ ^[a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9.-]*\.[a-z]+$ ]] || die "not a valid lower-case address: $1"
}

ask() {  # prompt; the answer goes to REPLY
  IFS= read -rsp "$1: " REPLY || die "no input"
  echo >&2
}

ask_new() {
  ask "$1 (at least 12 characters)"; local first=$REPLY
  (( ${#first} >= 12 )) || die "the password must have at least 12 characters"
  if [[ -t 0 ]]; then ask "Again"; [[ $REPLY == "$first" ]] || die "the passwords differ"; fi
  REPLY=$first
}

on_vps() {  # command; stdin goes along
  docker compose exec -T gateway ssh -i /keys/ssh -o BatchMode=yes -o ConnectTimeout=10 \
    -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/keys/known_hosts "$(setting VPS_SSH_USER)@10.99.0.1" "$1"
}

set_archive_login() {  # address, password, then the VPS command and its input
  local address=$1 password=$2 command=$3; shift 3
  printf '%s\n' "$password" | docker compose exec -T dovecot /bin/bash /opt/users.sh prepare "$address"
  printf '%s\n' "$@" | on_vps "$command $address" || die "the VPS did not confirm. Nothing changed here; run the same command again."
  docker compose exec -T dovecot /bin/bash /opt/users.sh commit </dev/null
}
