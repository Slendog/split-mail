#!/bin/bash
# Archive logins, run inside the dovecot container by scripts/. The password comes on stdin.
#   users.sh prepare <address>   write the new user list next to the current one
#   users.sh commit              make it the current one
set -euo pipefail
umask 027
cd /srv/accounts
case ${1:-} in
  prepare)
    IFS= read -r password
    hash=$(printf '%s\n%s\n' "$password" "$password" | doveadm pw -s SHA512-CRYPT -r 100000)
    { awk -F: -v a="$2" '$1 != a' users; echo "$2:$hash"; } > users.new
    chgrp dovecot users.new; chmod 640 users.new; sync users.new ;;
  commit) mv users.new users; sync . ;;
  *) echo "usage: users.sh prepare <address> | commit" >&2; exit 1 ;;
esac
