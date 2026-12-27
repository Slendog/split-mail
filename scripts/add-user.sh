#!/bin/bash
# Create a mail account on the VPS. Run it there; it asks for the password.
#   scripts/add-user.sh archive-queue@example.com   first, once per domain (use the puller's password)
#   scripts/add-user.sh alice@example.com
set -euo pipefail
cd "$(dirname "$0")/../public"
[[ $# -eq 1 ]] || { echo "usage: $0 <address>" >&2; exit 1; }
IFS= read -rsp "Password for $1 (at least 12 characters): " password; echo >&2
if [[ -t 0 ]]; then
  IFS= read -rsp "Again: " again; echo >&2
  [[ $password == "$again" ]] || { echo "error: the passwords differ" >&2; exit 1; }
fi
printf '%s\n' "$password" | docker compose exec -T mailserver /bin/bash /opt/split-mail/account.sh add "$1"
