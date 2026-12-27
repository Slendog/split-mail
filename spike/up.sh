#!/usr/bin/env bash
# Starts both halves of the spike on a private Docker network. Publishes no ports.
# Usage: up.sh <empty-or-existing-run-dir>
set -euo pipefail
RUN=$(realpath -m "${1:?run dir}")
HERE=$(cd "$(dirname "$0")" && pwd)
IMG=ghcr.io/docker-mailserver/docker-mailserver:18.1.2@sha256:97ee2cc59166fed5b1679087148e31b7f99d187aec6bbb3638cd924d0d49eecd
RC_IMG=roundcube/roundcubemail@sha256:3419ba24025fb25005f9721d43d055e4d8eaa4b5fd56fa8afb9c0c4869e9f1b4
NET=splitmail-spike
DOM=example.test
PWFILE="$HERE/test-passwords.local"   # gitignored; created with random values on first use
if [[ ! -f $PWFILE ]]; then
  # Alice's password has a space and Dovecot variable syntax on purpose: both must survive the config.
  ( umask 077
    printf 'alice=a%%{user} %s\nalice_new=n%%ss %s\nbob=%s\narchive-queue=%s\n' \
      "$(openssl rand -hex 8)" "$(openssl rand -hex 8)" "$(openssl rand -hex 8)" "$(openssl rand -hex 8)" > "$PWFILE" )
fi
declare -A PW=()
while IFS='=' read -r user pass; do [[ $user == alice_new ]] || PW[$user]=$pass; done < "$PWFILE"

docker rm -f splitmail-spike-vps splitmail-spike-lan splitmail-spike-rc >/dev/null 2>&1 || true
docker network inspect $NET >/dev/null 2>&1 || docker network create $NET >/dev/null
mkdir -p "$RUN"/{dms,crypt,lan,certs,roundcube} "$RUN"/archive/{alice,bob}@$DOM/Maildir/{cur,new,tmp}
cp "$HERE"/vps/* "$RUN/dms/"
cp "$HERE"/lan/* "$RUN/lan/"
cp "$HERE"/roundcube/* "$RUN/roundcube/"

openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 30 \
  -subj "/CN=mail.$DOM" -addext "subjectAltName=DNS:mail.$DOM" \
  -keyout "$RUN/certs/key.pem" -out "$RUN/certs/cert.pem" 2>/dev/null

: > "$RUN/dms/postfix-accounts.cf"; : > "$RUN/lan/users"
for u in "${!PW[@]}"; do
  hash=$(openssl passwd -6 "${PW[$u]}")
  echo "$u@$DOM|{SHA512-CRYPT}$hash" >> "$RUN/dms/postfix-accounts.cf"
  echo "$u@$DOM:{SHA512-CRYPT}$hash" >> "$RUN/lan/users"
  # The private key is wrapped with sha256(login password); Dovecot derives the same value at login.
  wrap=$(printf %s "${PW[$u]}" | sha256sum | cut -d' ' -f1)
  openssl ecparam -name prime256v1 -genkey -noout |
    openssl pkcs8 -topk8 -v2 aes-256-cbc -iter 100000 -passout "pass:$wrap" -out "$RUN/crypt/$u@$DOM.key"
  openssl pkey -in "$RUN/crypt/$u@$DOM.key" -passin "pass:$wrap" -pubout -out "$RUN/crypt/$u@$DOM.pub"
done
chmod 644 "$RUN"/crypt/* "$RUN"/certs/* "$RUN"/lan/* "$RUN"/dms/* "$RUN"/roundcube/*

docker run -d --name splitmail-spike-lan --network $NET --hostname lan.$DOM \
  -v "$RUN/lan:/spike:ro,z" -v "$RUN/archive:/srv/archive:ro,z" --entrypoint bash $IMG /spike/start.sh >/dev/null
docker run -d --name splitmail-spike-vps --network $NET --hostname mail.$DOM \
  -v "$RUN/dms:/tmp/docker-mailserver:z" -v "$RUN/crypt:/etc/dovecot/crypt:ro,z" -v "$RUN/certs:/certs:ro,z" \
  -e SSL_TYPE=manual -e SSL_CERT_PATH=/certs/cert.pem -e SSL_KEY_PATH=/certs/key.pem \
  -e ENABLE_RSPAMD=0 -e ENABLE_CLAMAV=0 -e ENABLE_FAIL2BAN=0 -e ENABLE_QUOTAS=0 \
  -e ENABLE_UPDATE_CHECK=0 -e POSTMASTER_ADDRESS=alice@$DOM $IMG >/dev/null

docker run -d --name splitmail-spike-rc --network $NET -v "$RUN/roundcube:/var/roundcube/config:ro,z" \
  -e ROUNDCUBEMAIL_DEFAULT_HOST=ssl://splitmail-spike-vps -e ROUNDCUBEMAIL_DEFAULT_PORT=993 \
  -e ROUNDCUBEMAIL_SMTP_SERVER=ssl://splitmail-spike-vps -e ROUNDCUBEMAIL_SMTP_PORT=465 $RC_IMG >/dev/null

for _ in $(seq 60); do
  docker exec splitmail-spike-vps bash -c 'ss -ltn | grep -q :993 && ss -ltn | grep -q :25' 2>/dev/null && { echo ready; exit 0; }
  sleep 1
done
echo "VPS container did not become ready" >&2; docker logs --tail 40 splitmail-spike-vps >&2; exit 1
