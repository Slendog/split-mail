#!/bin/bash
# Test the public side locally: start it, run test_public.py, remove it.
#   tests/e2e/public.sh <empty work dir> [--keep]
set -euo pipefail
REPO=$(cd "$(dirname "$0")/../.." && pwd)
export TEST_DIR; TEST_DIR=$(realpath -m "${1:?work dir}")
[[ ! -e $TEST_DIR ]] || [[ -z $(ls -A "$TEST_DIR") ]] || { echo "$TEST_DIR is not empty" >&2; exit 1; }
mkdir -p "$TEST_DIR"/{archive,data/caddy/caddy/certificates}

export COMPOSE_PROJECT_NAME=splitmail-test COMPOSE_FILE="$REPO/public/compose.yaml:$REPO/tests/e2e/public.override.yaml:$REPO/tests/e2e/alone.override.yaml"
export MAIL_HOST=mail.example.test POSTMASTER_ADDRESS=alice@example.test DATA_PATH=$TEST_DIR/data
export PYTHONDONTWRITEBYTECODE=1 CERT_ISSUER=internal CERT_ISSUER_DIR=local TEST_UID=$(id -u):$(id -g)

cleanup() {
  docker compose --profile manual down -v -t 5 >/dev/null 2>&1 || true
  # Files in the data folder belong to container users, so remove them from a container.
  docker run --rm -v "$TEST_DIR:/t:z" --entrypoint sh caddy:2-alpine -c 'rm -rf /t/data' >/dev/null 2>&1 || true
}
[[ ${2:-} == --keep ]] || trap cleanup EXIT

{ cat "$REPO/public/dms/postfix-main.cf"
  echo "dms_smtpd_sender_restrictions = permit_mynetworks"   # test senders have no DNS
  echo "postscreen_greet_wait = 1s"; } > "$TEST_DIR/postfix-main.cf"
echo "<?php \$config['imap_conn_options'] = \$config['smtp_conn_options'] = ['ssl' => ['cafile' => '/test-ca.pem']];" > "$TEST_DIR/test-ca.inc.php"

mkdir "$TEST_DIR/lan"; cp "$REPO"/spike/lan/* "$TEST_DIR/lan/"
sed -i "s/^mail_gid = .*/mail_gid = $(id -g)/" "$TEST_DIR/lan/dovecot.conf"

docker compose up -d --wait caddy 2>&1 | tail -1
docker compose exec -T caddy cat /data/caddy/pki/authorities/local/root.crt > "$TEST_DIR/ca.pem"
docker compose up -d mailserver roundcube 2>&1 | tail -1
python3 "${E2E_TEST:-$REPO/tests/e2e/test_public.py}" "$REPO" "$TEST_DIR" ${E2E_ARGS:-}
