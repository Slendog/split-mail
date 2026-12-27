#!/bin/bash
# DMS runs this on every start, before the services.
touch /tmp/docker-mailserver/sent-copies.cf
chmod 755 /etc/dovecot/crypt

cat > /etc/supervisor/conf.d/split-mail-ledger.conf <<'CONF'
[program:split-mail-ledger]
command=/usr/bin/python3 -u /opt/split-mail/ledger.py run
autostart=true
autorestart=true
startretries=1000000
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
CONF
supervisorctl update
