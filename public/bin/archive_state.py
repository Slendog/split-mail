#!/usr/bin/env python3
"""Tell Dovecot whether the LAN archive is reachable. Started by user-patches.sh.

A dead archive would make every folder listing fail, and mail apps then stop showing even the inbox. So new
logins get the real archive only while it answers. Otherwise they get a local stand-in whose folders are
listed but cannot be opened. Dovecot reads STATE at each login (see userdb archive-state in dovecot.cf).
"""
import os
import shutil
import socket
import subprocess
import time

ADDRESS = ("archive.internal", 143)
RUN = "/run/split-mail"
STATE = f"{RUN}/archive-state"
STAND_IN = f"{RUN}/archive-offline"
FOLDERS = ("INBOX", "Sent", "Junk")
POLL = 5
CONFIRM = 2  # answers in a row before changing state, so one lost packet changes nothing

# passwd-file lines; the extra fields are the eighth column.
OFFLINE = "imap:::::::\n"
ONLINE = "imap:::::::userdb_namespace/archive/mail_driver=imapc userdb_namespace/archive/mail_path=\n"


def reachable():
    try:
        with socket.create_connection(ADDRESS, 2) as s:
            s.settimeout(2)
            return s.recv(4) == b"* OK"
    except OSError:
        return False


def write_state(online):
    with open(STATE + ".new", "w") as f:
        f.write(ONLINE if online else OFFLINE)
    os.chmod(STATE + ".new", 0o644)
    os.replace(STATE + ".new", STATE)


def make_stand_in():
    """Folders that are listed but refuse to open: "cur" is a plain file where Dovecot expects a directory.

    They must not open as empty folders, because a mail app would then drop its own copy of the message list.
    """
    shutil.rmtree(STAND_IN, ignore_errors=True)
    for folder in (STAND_IN, *(f"{STAND_IN}/.{name}" for name in FOLDERS)):
        os.makedirs(folder, exist_ok=True)
        open(f"{folder}/cur", "w").close()


def main():
    os.umask(0o022)
    os.makedirs(RUN, exist_ok=True)
    make_stand_in()
    online = reachable()
    write_state(online)
    print(f"archive: {'online' if online else 'offline'}", flush=True)
    different = 0
    while True:
        time.sleep(POLL)
        different = different + 1 if reachable() != online else 0
        if different < CONFIRM:
            continue
        online, different = not online, 0
        write_state(online)
        print(f"archive: {'online' if online else 'offline'}", flush=True)
        if online:
            # Sessions opened during the outage keep the stand-in. Mail apps reconnect by themselves.
            subprocess.run(["doveadm", "kick", "*"], capture_output=True, timeout=30)


if __name__ == "__main__":
    main()
