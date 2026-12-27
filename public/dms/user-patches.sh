#!/bin/bash
# DMS runs this on every start, before the services.
touch /tmp/docker-mailserver/sent-copies.cf
chmod 755 /etc/dovecot/crypt

for name in ledger archive_state; do
  cat > "/etc/supervisor/conf.d/split-mail-$name.conf" <<CONF
[program:split-mail-$name]
command=/usr/bin/python3 -u /opt/split-mail/$name.py$([[ $name == ledger ]] && echo " run")
autostart=true
autorestart=true
startretries=1000000
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
CONF
done
supervisorctl update
