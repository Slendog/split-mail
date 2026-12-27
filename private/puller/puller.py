#!/usr/bin/env python3
"""Pull mail from the VPS archive queue, archive it, then mark it $Archived.

The mark is the confirmation. The VPS removes only marked items, so an unmarked message is never lost.
"""
import argparse
import imaplib
import json
import logging
import os
import re
import signal
import socket
import sqlite3
import ssl
import sys
import threading
import time
from pathlib import Path

import store as archive

MARK = "$Archived"
log = logging.getLogger("puller")


class QueueError(Exception):
    """The server answered in a way that makes it unsafe to continue with this message."""


class TunnelIMAP(imaplib.IMAP4_SSL):
    """Connects to the tunnel address but checks the certificate against the mail server's name."""

    def __init__(self, name, address, port, context, timeout):
        self._address = address
        super().__init__(name, port, ssl_context=context, timeout=timeout)

    def _create_socket(self, timeout):
        sock = socket.create_connection((self._address, self.port), timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


def connect(env):
    context = ssl.create_default_context(cafile=env.get("QUEUE_CA_FILE") or None)
    imap = TunnelIMAP(env["QUEUE_TLS_NAME"], env.get("QUEUE_ADDRESS") or env["QUEUE_TLS_NAME"],
                      int(env.get("QUEUE_PORT") or 993), context, timeout=60)
    imap.login(env["QUEUE_USER"], Path(env["QUEUE_PASSWORD_FILE"]).read_text().rstrip("\r\n"))
    return imap


def expect_ok(what, answer):
    typ, data = answer
    if typ != "OK":
        raise QueueError(f"{what} failed: {typ} {data!r}")
    return data


def fetch(imap, uid):
    """(raw bytes, arrival time)"""
    data = expect_ok("fetch", imap.uid("FETCH", str(uid), "(UID INTERNALDATE RFC822.SIZE BODY.PEEK[])"))
    bodies = [part[1] for part in data if isinstance(part, tuple)]
    meta = b" ".join(part[0] if isinstance(part, tuple) else part for part in data if part)
    size = re.search(rb"RFC822\.SIZE (\d+)", meta)
    got_uid = re.search(rb"\bUID (\d+)", meta)
    date = imaplib.Internaldate2tuple(meta)
    if len(bodies) != 1 or not size or not date or not got_uid or int(got_uid[1]) != uid:
        raise QueueError("incomplete fetch answer")
    if len(bodies[0]) != int(size[1]):
        raise QueueError(f"size mismatch: got {len(bodies[0])} bytes, server says {int(size[1])}")
    return bodies[0], int(time.mktime(date))


def mark(imap, uid):
    data = expect_ok("mark", imap.uid("STORE", str(uid), "+FLAGS", f"({MARK})"))
    if MARK.encode() not in b" ".join(d for d in data if d):
        raise QueueError("server did not keep the mark")


def run_once(imap, store):
    """Archive everything waiting. Returns (archived, failed). Disk and connection errors end the pass."""
    expect_ok("select", imap.select("INBOX"))
    validity = imap.response("UIDVALIDITY")[1]
    if not validity or not validity[0]:
        raise QueueError("server sent no UIDVALIDITY")
    validity = int(validity[0])
    waiting = expect_ok("search", imap.uid("SEARCH", "UNKEYWORD", MARK))
    done = failed = 0
    for uid in map(int, (waiting[0] or b"").split()):
        try:
            row = store.find(validity, uid)
            if row is None:
                raw, received_at = fetch(imap, uid)
                archive.checkpoint("fetched")
                row = store.add(validity, uid, raw, received_at)
                if row is None:
                    raise OSError("message is not readable after archiving")
                if row["user"] == archive.UNASSIGNED:
                    log.warning("queue uid %d has no valid owner tag; archived under %s", uid, archive.UNASSIGNED)
            store.publish(row)
            mark(imap, uid)
            archive.checkpoint("marked")
            done += 1
        except imaplib.IMAP4.abort:
            raise  # the connection is gone
        except (QueueError, imaplib.IMAP4.error) as e:
            failed += 1
            log.error("queue uid %d left in the queue: %s", uid, e)
    return done, failed


def write_status(root, **fields):
    """For monitoring: the time of the last pass and of the last fully successful one."""
    path = Path(root) / "status.json"
    try:
        old = json.loads(path.read_text())
    except (OSError, ValueError):
        old = {}
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps({**old, **fields}))
    os.replace(tmp, path)


def attempt(env, store):
    """One pass. True if nothing went wrong."""
    now, error = int(time.time()), None
    try:
        imap = connect(env)
        try:
            done, failed = run_once(imap, store)
        finally:
            try:
                imap.logout()
            except (OSError, imaplib.IMAP4.error):
                pass
        if done or failed:
            log.info("archived %d, failed %d", done, failed)
        if failed:
            error = f"{failed} messages could not be archived"
    except (OSError, imaplib.IMAP4.error, QueueError, sqlite3.Error) as e:
        error = f"{type(e).__name__}: {e}"
        log.error("pass stopped: %s", error)
    try:
        write_status(store.root, last_pass=now, error=error, **({} if error else {"last_ok": now}))
    except OSError as e:
        log.error("cannot write status: %s", e)
    return error is None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="run one pass, then exit (1 on any error)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o027)
    env = os.environ
    store = archive.Store(env["ARCHIVE_ROOT"])
    if args.once:
        sys.exit(0 if attempt(env, store) else 1)
    stop = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stop.set())
    interval = int(env.get("POLL_SECONDS") or 60)
    delay = interval
    while not stop.is_set():
        delay = interval if attempt(env, store) else min(delay * 2, 900)
        stop.wait(delay)


if __name__ == "__main__":
    main()
