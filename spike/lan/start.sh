#!/bin/bash
set -e
groupadd -g 5000 vmail 2>/dev/null || true
useradd -u 5000 -g 5000 -d /srv/archive vmail 2>/dev/null || true
mkdir -p /srv/index /run/dovecot-volatile && chown 5000:5000 /srv/index /run/dovecot-volatile
exec dovecot -F -c /spike/dovecot.conf
