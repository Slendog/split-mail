#!/bin/bash
# First setup of the LAN side. Safe to repeat.
#   scripts/setup-lan.sh          create folders and keys, start, and print the keys the VPS needs
#   scripts/setup-lan.sh queue    once the tunnel works: create the archive queue account on the VPS
. "$(dirname "$0")/common.sh"
ROOT=$(setting ARCHIVE_PATH) ID=$(setting ARCHIVE_UID):$(setting ARCHIVE_GID)
case ${1:-} in
  "")
    mkdir -p "$ROOT"/{mail/maildir,index,accounts,gateway,secrets}
    docker compose build -q
    # Through a container, so this works without root on the host.
    docker run --rm --network none -v "$ROOT/mail:/mail:z" -v "$ROOT/secrets:/secrets:z" --entrypoint /bin/bash split-mail-dovecot -c "
      set -e; umask 077; cd /secrets
      [[ -s queue_password ]] || { head -c 32 /dev/urandom | base64 | tr -d '/+=\n' > new; mv new queue_password; }
      chown $ID /mail /mail/maildir queue_password; chmod 750 /mail /mail/maildir; chmod 400 queue_password"
    docker compose up -d
    sleep 2
    docker compose logs --no-log-prefix gateway | grep "public key:" | sort -u ;;
  queue)
    docker compose exec -T puller cat /secrets/queue_password </dev/null |
      { cat; echo; } | on_vps "add $(setting QUEUE_USER)" ;;
  *) die "usage: $0 [queue]" ;;
esac
