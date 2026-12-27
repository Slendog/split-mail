#!/bin/bash
# Create a mail user. Run on the LAN; it sets up the VPS as well.
#   scripts/add-user.sh alice@example.com
. "$(dirname "$0")/common.sh"
[[ $# -eq 1 ]] || die "usage: $0 <address>"
check_address "$1"
[[ $1 != archive-queue@* ]] || die "setup-lan.sh creates the archive queue"
ask_new "Password for $1"
docker compose exec -T puller python3 /app/store.py /archive "$1" </dev/null
set_archive_login "$1" "$REPLY" add "$REPLY"
