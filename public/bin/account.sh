#!/bin/bash
# Account changes, run inside the mail container by scripts/vps-account.sh.
# Passwords come on stdin, one per line, so they never show in a process list.
#   account.sh add <address>       stdin: password. "archive-queue@<domain>" creates the archive queue.
#   account.sh passwd <address>    stdin: old password, new password
# Repeating a finished command succeeds, so the LAN can retry after a lost connection.
set -euo pipefail
umask 077
CONFIG=/tmp/docker-mailserver
ACCOUNTS=$CONFIG/postfix-accounts.cf ALIASES=$CONFIG/postfix-virtual.cf SENT=$CONFIG/sent-copies.cf
CRYPT=/etc/dovecot/crypt

die() { echo "error: $*" >&2; exit 1; }
wrap_secret() { printf %s "$1" | sha256sum | cut -d' ' -f1; }  # what Dovecot derives at login

read_password() {
  IFS= read -r REPLY || die "no $1 given"
  (( ${#REPLY} >= 12 )) || die "$1 must have at least 12 characters"
}

hash_password() {
  printf %s "$1" | perl -e 'local $/; my $p = <STDIN>; open my $r, "<", "/dev/urandom"; read $r, my $b, 12;
    my $s = unpack("H*", $b); print crypt($p, "\$6\$rounds=100000\$" . substr($s, 0, 16) . "\$")'
}

replace_file() {  # stdin becomes the new content; readers see the old or the new file, never half of one
  local tmp; tmp=$(mktemp "$1.XXXXXX")
  cat > "$tmp"; chmod 644 "$tmp"; sync "$tmp"; mv "$tmp" "$1"
}

account_line() {  # address, password, key file
  local extra="userdb_crypt_global_private_key/main/crypt_private_key_file=$3"
  [[ $1 == archive-queue@* ]] && extra+=" allow_nets=${QUEUE_ALLOW_NETS:?}"
  echo "$1|{SHA512-CRYPT}$(hash_password "$2")|$extra"
}

wait_ready() {  # a change made before this watcher runs would never be applied
  for _ in $(seq 180); do supervisorctl status changedetector | grep -q RUNNING && return; sleep 0.5; done
  die "the mail server is not ready; check its log"
}

wait_applied() {  # DMS notices the changed file within seconds
  for _ in $(seq 60); do grep -qF "$1" /etc/dovecot/userdb && return; sleep 0.5; done
  die "the mail server did not pick up the change; check its log"
}

key_file() { awk -F'|' -v a="$ADDRESS" '$1 == a { print $3 }' "$ACCOUNTS" | grep -o 'crypt_private_key_file=[^ ]*' | cut -d= -f2-; }
opens() { SECRET=$(wrap_secret "$1") openssl pkey -in "$(key_file)" -passin env:SECRET -noout 2>/dev/null; }

ACTION=${1:-} ADDRESS=${2:-}
[[ $ADDRESS =~ ^[a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9.-]*\.[a-z]+$ ]] || die "not a valid lower-case address: $ADDRESS"
NAME=${ADDRESS%@*} DOMAIN=${ADDRESS#*@} DIR=$CRYPT/$ADDRESS
exec 9> "$CRYPT/.lock"; flock 9
touch "$ACCOUNTS" "$ALIASES" "$SENT"; chmod 644 "$ACCOUNTS" "$ALIASES" "$SENT"
# With no account at all, DMS waits for the first one before it starts its services.
[[ ! -s $ACCOUNTS ]] || wait_ready
exists() { awk -F'|' -v a="$1" '$1 == a { f = 1 } END { exit !f }' "$ACCOUNTS"; }

case $ACTION in
  add)
    read_password password; password=$REPLY
    if exists "$ADDRESS"; then
      opens "$password" || die "$ADDRESS already exists"
      echo "$ADDRESS already exists with this password"; exit 0
    fi
    awk -v a="$ADDRESS" '$1 == a { f = 1 } END { exit !f }' "$ALIASES" && die "$ADDRESS is already an alias"
    [[ -e $DIR ]] && die "$DIR exists; mail encrypted with that key may still be there"
    [[ $NAME == archive-queue ]] || exists "archive-queue@$DOMAIN" || die "create archive-queue@$DOMAIN first"
    KEY=$DIR/$(date +%s).key
    install -d -m 750 -o root -g vmail "$DIR"
    openssl ecparam -name prime256v1 -genkey -noout | SECRET=$(wrap_secret "$password") \
      openssl pkcs8 -topk8 -v2 aes-256-cbc -iter 100000 -passout env:SECRET -out "$KEY"
    SECRET=$(wrap_secret "$password") openssl pkey -in "$KEY" -passin env:SECRET -pubout -out "$DIR/public.pem"
    chown root:vmail "$DIR"/*; chmod 640 "$DIR"/*; sync
    if [[ $NAME != archive-queue ]]; then
      # Archive copies must be in place before the account can send or receive.
      queue="archive-queue+%s$NAME=$DOMAIN@$DOMAIN"
      { cat "$ALIASES"; printf "%s %s,$queue\n" "$ADDRESS" "$ADDRESS" ""; } | replace_file "$ALIASES"
      { cat "$SENT"; printf "%s BCC $queue\n" "$ADDRESS" "sent="; } | replace_file "$SENT"
    fi
    { cat "$ACCOUNTS"; account_line "$ADDRESS" "$password" "$KEY"; } | replace_file "$ACCOUNTS"
    wait_applied "$KEY"; wait_ready
    if [[ $NAME != archive-queue ]]; then
      for box in INBOX Sent Junk; do doveadm mailbox subscribe -u "$ADDRESS" "Archive/$box"; done
    fi
    echo "created $ADDRESS" ;;
  passwd)
    exists "$ADDRESS" || die "$ADDRESS does not exist"
    read_password "old password"; old=$REPLY
    read_password "new password"; new=$REPLY
    if opens "$new"; then echo "$ADDRESS already has this password"; exit 0; fi
    KEY=$DIR/$(date +%s%N).key
    OLD=$(wrap_secret "$old") NEW=$(wrap_secret "$new") openssl pkcs8 -topk8 -v2 aes-256-cbc -iter 100000 \
      -in "$(key_file)" -passin env:OLD -passout env:NEW -out "$KEY" 2>/dev/null || { rm -f "$KEY"; die "the old password is wrong"; }
    chown root:vmail "$KEY"; chmod 640 "$KEY"; sync "$KEY"
    LINE=$(account_line "$ADDRESS" "$new" "$KEY")
    LINE=$LINE awk -F'|' -v a="$ADDRESS" '$1 == a { print ENVIRON["LINE"]; next } { print }' "$ACCOUNTS" | replace_file "$ACCOUNTS"
    wait_applied "$KEY"
    # The old file still opens with the old password. Remove it and anything left by an interrupted run.
    find "$DIR" -name '*.key' ! -path "$KEY" -exec shred -u {} +
    echo "changed the password of $ADDRESS" ;;
  *) die "usage: account.sh add|passwd <address>" ;;
esac
