#!/bin/bash
# Test both sides together, set up the way the README says: start them, run test_both.py, remove them.
#   tests/e2e/both.sh <empty work dir> [--keep]
# Uses real WireGuard if the host has the module loaded (modprobe wireguard), otherwise a plain network in its place.
# The account commands go through a real SSH server, started here as the current user on the test network only.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/../.." && pwd); E2E=$REPO/tests/e2e
export TEST_DIR; TEST_DIR=$(realpath -m "${1:?work dir}")
[[ ! -e $TEST_DIR ]] || [[ -z $(ls -A "$TEST_DIR") ]] || { echo "$TEST_DIR is not empty" >&2; exit 1; }
mkdir -p "$TEST_DIR"/{data/caddy/caddy/certificates,lan,stub,ssh}

export PYTHONDONTWRITEBYTECODE=1
PUBLIC=(COMPOSE_PROJECT_NAME=splitmail-test "COMPOSE_FILE=$REPO/public/compose.yaml:$E2E/public.override.yaml:$E2E/tunnel-public.override.yaml")
export LAN_PROJECT=splitmail-testlan LAN_FILES="$REPO/private/compose.yaml:$E2E/tunnel-private.override.yaml"
LAN=("COMPOSE_PROJECT_NAME=$LAN_PROJECT" "COMPOSE_FILE=$LAN_FILES")
export MAIL_HOST=mail.example.test POSTMASTER_ADDRESS=alice@example.test DATA_PATH=$TEST_DIR/data CERT_ISSUER=internal CERT_ISSUER_DIR=local
export SSH_TARGET=10.98.0.1:2222 LAN_WG_PUBLIC_KEY=
export ARCHIVE_PATH=$TEST_DIR/lan ARCHIVE_UID ARCHIVE_GID QUEUE_TLS_NAME=$MAIL_HOST QUEUE_USER=archive-queue@example.test POLL_SECONDS=2
ARCHIVE_UID=$(id -u) ARCHIVE_GID=$(id -g)
export VPS_SSH_USER VPS_WG_PUBLIC_KEY=; VPS_SSH_USER=$(id -un)

if [[ -d /sys/module/wireguard ]]; then
  echo "tunnel: real WireGuard"
  SUBNET=10.96.0 VPS_IP=10.96.0.1 LAN_IP=10.96.0.2
else
  echo "tunnel: STAND-IN, a plain network (run 'sudo modprobe wireguard' to test the real one)"
  SUBNET=10.99.0 VPS_IP=10.99.0.1 LAN_IP=10.99.0.2
  printf '#!/bin/sh\nexit 0\n' > "$TEST_DIR/stub/ip"
  printf '#!/bin/sh\n[ "$1" = set ] || exec /usr/bin/wg "$@"\n' > "$TEST_DIR/stub/wg"
  chmod 755 "$TEST_DIR"/stub/*
fi
export VPS_IP LAN_IP VPS_WG_ENDPOINT=$VPS_IP:51820

cleanup() {
  [[ ! -s $TEST_DIR/ssh/pid ]] || kill "$(cat "$TEST_DIR/ssh/pid")" 2>/dev/null || true
  env "${LAN[@]}" docker compose down -v -t 5 >/dev/null 2>&1 &
  env "${PUBLIC[@]}" docker compose down -v -t 5 >/dev/null 2>&1 &
  wait
  docker network rm splitmail-test-internet >/dev/null 2>&1 || true
  # Files in these folders belong to container users, so remove them from a container.
  docker run --rm -v "$TEST_DIR:/t:z" --entrypoint sh caddy:2-alpine -c 'rm -rf /t/data /t/lan' >/dev/null 2>&1 || true
}
[[ ${2:-} == --keep ]] || trap cleanup EXIT

{ cat "$REPO/public/dms/postfix-main.cf"
  echo "dms_smtpd_sender_restrictions = permit_mynetworks"   # test senders have no DNS
  echo "postscreen_greet_wait = 1s"; } > "$TEST_DIR/postfix-main.cf"
docker network create --subnet "$SUBNET.0/24" --gateway "$SUBNET.254" splitmail-test-internet >/dev/null

# VPS, then LAN, both still without the other's key
env "${PUBLIC[@]}" docker compose build -q gateway
env "${PUBLIC[@]}" docker compose up -d --wait caddy gateway 2>&1 | tail -1
env "${PUBLIC[@]}" docker compose exec -T caddy cat /data/caddy/pki/authorities/local/root.crt > "$TEST_DIR/ca.pem"
env "${LAN[@]}" "$REPO/scripts/setup-lan.sh" 2>/dev/null > "$TEST_DIR/lan-keys"
LAN_WG_PUBLIC_KEY=$(sed -n 's/.*WireGuard public key: //p' "$TEST_DIR/lan-keys")
VPS_WG_PUBLIC_KEY=$(env "${PUBLIC[@]}" docker compose logs --no-log-prefix gateway | sed -n 's/.*WireGuard public key: //p' | tail -1)
[[ -n $LAN_WG_PUBLIC_KEY && -n $VPS_WG_PUBLIC_KEY ]] || { echo "a gateway printed no key" >&2; exit 1; }

# The VPS's SSH server
{ printf '#!/bin/bash\n'; for v in "${PUBLIC[@]}"; do printf 'export %q\n' "$v"; done
  for v in TEST_DIR MAIL_HOST POSTMASTER_ADDRESS DATA_PATH CERT_ISSUER CERT_ISSUER_DIR SSH_TARGET LAN_WG_PUBLIC_KEY VPS_IP; do printf 'export %s=%q\n' "$v" "${!v}"; done
  printf 'exec %q\n' "$REPO/scripts/vps-account.sh"; } > "$TEST_DIR/ssh/command"
chmod 755 "$TEST_DIR/ssh/command"
echo "restrict,command=\"$TEST_DIR/ssh/command\" $(sed -n 's/.*SSH public key: //p' "$TEST_DIR/lan-keys")" > "$TEST_DIR/ssh/authorized"
ssh-keygen -q -t ed25519 -N '' -f "$TEST_DIR/ssh/host"
printf '%s\n' "ListenAddress ${SSH_TARGET}" "HostKey $TEST_DIR/ssh/host" "AuthorizedKeysFile $TEST_DIR/ssh/authorized" "PidFile $TEST_DIR/ssh/pid" \
  "AllowUsers $VPS_SSH_USER" "PasswordAuthentication no" "KbdInteractiveAuthentication no" "UsePAM no" "StrictModes no" > "$TEST_DIR/ssh/config"
/usr/sbin/sshd -f "$TEST_DIR/ssh/config" -E "$TEST_DIR/ssh/log"

env "${PUBLIC[@]}" docker compose up -d mailserver gateway 2>&1 | tail -1
env "${LAN[@]}" docker compose up -d 2>&1 | tail -1
env "${PUBLIC[@]}" python3 "$E2E/test_both.py" "$REPO" "$TEST_DIR"
