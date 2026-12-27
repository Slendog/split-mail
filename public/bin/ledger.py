#!/usr/bin/env python3
"""Expiry ledger. Runs inside the mail container, without any decryption key.

It learns from the mail log which mailbox copy belongs to which Postfix queue ID, records which queue
items the LAN has marked $Archived, and only then removes those items from the queue. A lost log line
means a mailbox copy is never listed as archived, so it is kept, not deleted.

    ledger.py run      follow the log and process marks (started by user-patches.sh)
    ledger.py list     mailbox copies whose archive copy is confirmed: user, folder, guid, time confirmed
    ledger.py status   counters for monitoring, as JSON
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

LOG = "/var/log/mail/mail.log"
DB = "/var/lib/split-mail/ledger.db"
MARK = "$Archived"
POLL = 5

SAVE = re.compile(r"^\S+ \S+ dovecot: (lmtp|imap)\(([^()\s]+)\)<\d+><([^<>\s]+)>: Mailbox .*?: save: "
                  r"box=(.*?), uid=(\d+), msgid=(.*), size=\d+$")
SENT = re.compile(r"^\S+ \S+ postfix/lmtp\[\d+\]: (\w+): to=<([^<>\s]+)>, .*status=sent \(250 2\.0\.0 <[^<>\s]*> (\S+) Saved\)$")
TAG = re.compile(r"^archive-queue\+(sent=)?([^+\s@]+)(?:\+[^\s@]*)?@")

SCHEMA = """
CREATE TABLE IF NOT EXISTS position (one INTEGER PRIMARY KEY CHECK (one = 1), offset INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS saves (       -- a message written to a mailbox
    id INTEGER PRIMARY KEY, via TEXT, session TEXT, user TEXT, box TEXT, uid INTEGER, msgid TEXT,
    guid TEXT, saved_at INTEGER);        -- guid: NULL = not looked up yet, '' = already gone
CREATE INDEX IF NOT EXISTS saves_session ON saves (session);
CREATE INDEX IF NOT EXISTS saves_guid ON saves (guid);
CREATE TABLE IF NOT EXISTS deliveries (  -- Postfix queue ID for an LMTP session
    session TEXT PRIMARY KEY, qid TEXT, address TEXT);
CREATE TABLE IF NOT EXISTS confirmed (   -- the LAN has archived this queue item
    guid TEXT PRIMARY KEY, person TEXT, sent INTEGER, qid TEXT, msgid TEXT, at INTEGER);
CREATE INDEX IF NOT EXISTS confirmed_qid ON confirmed (qid, person);
"""

ARCHIVED = """
SELECT s.user, s.box, s.guid, c.at FROM saves s JOIN deliveries d USING (session)
    JOIN confirmed c ON c.qid = d.qid AND c.person = s.user AND c.sent = 0
    WHERE s.via = 'lmtp' AND s.guid != ''
UNION
SELECT s.user, s.box, s.guid, c.at FROM saves s
    JOIN confirmed c ON c.msgid = s.msgid AND c.person = s.user AND c.sent = 1
    WHERE s.via = 'imap' AND s.box = 'Sent' AND s.guid != '' AND s.msgid LIKE '<_%>'
ORDER BY 1, 2, 4
"""


def open_db(path=DB):
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA synchronous = EXTRA")
    db.executescript(SCHEMA)
    return db


def person_of(address):
    """(person, is_sent) for an archive-queue address, or (None, False)."""
    m = TAG.match(address or "")
    if not m or "=" not in m[2]:
        return None, False
    local, _, domain = m[2].lower().rpartition("=")
    return f"{local}@{domain}", bool(m[1])


def read_log(db):
    """Store new log lines. Rotation copies the log to mail.log.1 and truncates it, so finish that copy first."""
    row = db.execute("SELECT offset FROM position").fetchone()
    offset = row[0] if row else 0
    try:
        size = os.path.getsize(LOG)
    except FileNotFoundError:
        return
    parts = [(LOG, offset)] if size >= offset else [(LOG + ".1", offset), (LOG, 0)]
    if parts == [(LOG, size)]:
        return
    with db:
        for path, start in parts:
            try:
                f = open(path, "rb")
            except FileNotFoundError:
                continue
            with f:
                f.seek(start)
                offset = start
                for raw in f:
                    if not raw.endswith(b"\n"):
                        break  # still being written
                    offset += len(raw)
                    line = raw.decode("utf-8", "replace").rstrip("\n")
                    if m := SAVE.match(line):
                        db.execute("INSERT INTO saves (via, session, user, box, uid, msgid, saved_at) VALUES (?,?,?,?,?,?,?)",
                                   (m[1], m[3], m[2].lower(), m[4], int(m[5]), m[6], int(time.time())))
                    elif m := SENT.match(line):
                        db.execute("INSERT OR REPLACE INTO deliveries VALUES (?,?,?)", (m[3], m[1], m[2].lower()))
        db.execute("INSERT OR REPLACE INTO position VALUES (1, ?)", (offset,))


def doveadm(*args):
    r = subprocess.run(["doveadm", *args], capture_output=True, text=True, timeout=120)
    if r.returncode not in (0, 68):  # 68: nothing found
        raise RuntimeError(f"doveadm {args[0]} failed: {r.stderr.strip()[:300]}")
    return r.stdout


def fetch_guids(user, *query):
    """{uid: guid}"""
    out = doveadm("-f", "tab", "fetch", "-u", user, "uid guid", *query)
    return {int(u): g for u, g in (line.split("\t") for line in out.splitlines()[1:] if "\t" in line)}


def pin_guids(db):
    """Replace UIDs by GUIDs, which stay unique even if a mailbox is ever recreated."""
    groups = {}
    for rowid, user, box, uid in db.execute("SELECT id, user, box, uid FROM saves WHERE guid IS NULL ORDER BY id LIMIT 2000"):
        groups.setdefault((user, box), []).append((rowid, uid))
    for (user, box), rows in groups.items():
        found = fetch_guids(user, "mailbox", box, "uid", ",".join(str(u) for _, u in rows))
        with db:
            db.executemany("UPDATE saves SET guid = ? WHERE id = ?", [(found.get(u, ""), i) for i, u in rows])


def process_marks(db):
    """Record archived queue items, then remove them. Safe to repeat after a crash."""
    for (queue,) in db.execute("SELECT DISTINCT user FROM saves WHERE user LIKE 'archive-queue@%'").fetchall():
        marked = fetch_guids(queue, "mailbox", "INBOX", "KEYWORD", MARK)
        with db:
            for guid in marked.values():
                row = db.execute("SELECT d.qid, d.address, s.msgid FROM saves s LEFT JOIN deliveries d USING (session) "
                                 "WHERE s.guid = ? AND s.user = ?", (guid, queue)).fetchone() or (None, None, None)
                person, sent = person_of(row[1])
                if person is None:
                    print(f"ledger: no log record for archived queue item {guid}; its inbox copy will be kept", flush=True)
                db.execute("INSERT OR IGNORE INTO confirmed VALUES (?,?,?,?,?,?)",
                           (guid, person, sent, row[0], row[2], int(time.time())))
        for start in range(0, len(marked), 500):
            uids = ",".join(map(str, list(marked)[start:start + 500]))
            doveadm("expunge", "-u", queue, "mailbox", "INBOX", "KEYWORD", MARK, "uid", uids)


def run():
    db = open_db()
    while True:
        try:
            read_log(db)
            pin_guids(db)
            process_marks(db)
        except (RuntimeError, OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as e:
            print(f"ledger: {type(e).__name__}: {e}", flush=True)
        time.sleep(POLL)


def status(db):
    one = lambda q: db.execute(q).fetchone()[0]
    return {"confirmed": one("SELECT count(*) FROM confirmed"),
            "confirmed_without_record": one("SELECT count(*) FROM confirmed WHERE person IS NULL"),
            "guids_pending": one("SELECT count(*) FROM saves WHERE guid IS NULL")}


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) == 2 else ""
    if command == "run":
        run()
    elif command == "list":
        for r in open_db().execute(ARCHIVED):
            print(*r, sep="\t")
    elif command == "status":
        print(json.dumps(status(open_db())))
    else:
        sys.exit(__doc__)
