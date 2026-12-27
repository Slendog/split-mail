#!/bin/bash
# The only command the LAN's SSH key may run on the VPS. In ~/.ssh/authorized_keys of VPS_SSH_USER:
#   restrict,command="/path/to/split-mail/scripts/vps-account.sh" ssh-ed25519 AAAA... split-mail-accounts
set -euo pipefail
request=${SSH_ORIGINAL_COMMAND:-$*}
[[ $request =~ ^(add|passwd)\ ([a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9.-]*\.[a-z]+)$ ]] || { echo "error: request refused" >&2; exit 1; }
action=${BASH_REMATCH[1]} address=${BASH_REMATCH[2]}
cd "$(dirname "$0")/../public"
exec docker compose exec -T mailserver /bin/bash /opt/split-mail/account.sh "$action" "$address"
