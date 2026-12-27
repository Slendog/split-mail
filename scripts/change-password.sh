#!/bin/bash
# Change a mail password. Run on the LAN; it changes the VPS as well.
# It needs the old password: without it the mail stored on the VPS cannot be unlocked.
. "$(dirname "$0")/common.sh"
[[ $# -eq 1 ]] || die "usage: $0 <address>"
check_address "$1"
ask "Old password"; old=$REPLY
ask_new "New password"
set_archive_login "$1" "$REPLY" passwd "$old" "$REPLY"
