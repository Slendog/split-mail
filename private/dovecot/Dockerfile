# Read-only archive server. Debian packages, the same Dovecot version as on the VPS.
FROM debian:13-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends dovecot-imapd dovecot-flatcurve >/dev/null \
 && rm -rf /var/lib/apt/lists/* /etc/dovecot/*
COPY dovecot.conf /etc/dovecot/dovecot.conf
COPY start.sh users.sh /opt/
ENTRYPOINT ["/bin/bash", "/opt/start.sh"]
