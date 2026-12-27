#!/bin/bash
# The archive belongs to another user. Dovecot only shares its group, and the mount is read-only as well.
set -euo pipefail
getent group "$ARCHIVE_GID" >/dev/null || groupadd -g "$ARCHIVE_GID" archive
GROUP=$(getent group "$ARCHIVE_GID" | cut -d: -f1)
id reader >/dev/null 2>&1 || useradd -r -M -g "$ARCHIVE_GID" -d /nonexistent reader
printf 'mail_uid = reader\nmail_gid = %s\n' "$GROUP" > /etc/dovecot/ids.conf
mkdir -p /srv/index /run/dovecot-volatile
chown "reader:$GROUP" /srv/index /run/dovecot-volatile
[[ -e /srv/accounts/users ]] || install -m 640 -g dovecot /dev/null /srv/accounts/users
exec dovecot -F
