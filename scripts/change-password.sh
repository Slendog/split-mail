#!/bin/bash
# Change a mail password on the VPS. It needs the old one: without it the stored mail cannot be unlocked.
set -euo pipefail
cd "$(dirname "$0")/../public"
[[ $# -eq 1 ]] || { echo "usage: $0 <address>" >&2; exit 1; }
IFS= read -rsp "Old password: " old; echo >&2
IFS= read -rsp "New password (at least 12 characters): " new; echo >&2
if [[ -t 0 ]]; then
  IFS= read -rsp "Again: " again; echo >&2
  [[ $new == "$again" ]] || { echo "error: the passwords differ" >&2; exit 1; }
fi
printf '%s\n%s\n' "$old" "$new" | docker compose exec -T mailserver /bin/bash /opt/split-mail/account.sh passwd "$1"
