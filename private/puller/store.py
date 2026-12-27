"""Durable archive: .eml files (the source of truth), a SQLite index and a Maildir view for Dovecot.

Layout under the root:
    eml/<user>/<yyyy>/<mm>/<sha256>-<uid>.eml
    maildir/<user>/Maildir/{cur,new,tmp}   hard links to the .eml files; also .Sent and .Junk
    puller.db, tmp/, lock
"""
import fcntl
import hashlib
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

UNASSIGNED = "_unassigned"


def checkpoint(name):
    """Does nothing. Crash tests replace it to kill the process at a known point."""


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def make_dirs(path):
    """mkdir -p that also makes each new directory entry durable."""
    missing = []
    while not path.is_dir():
        missing.append(path)
        path = path.parent
    for p in reversed(missing):
        p.mkdir(mode=0o750, exist_ok=True)
        fsync_dir(p.parent)


def file_sha256(path):
    """Hash of the file, read from disk rather than the page cache where possible. None if missing."""
    try:
        with open(path, "rb") as f:
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            return hashlib.file_digest(f, "sha256").hexdigest()
    except FileNotFoundError:
        return None


def classify(raw):
    """(user, folder) from the headers our own mail server added. Folder is INBOX, Sent or Junk.

    The Delivered-To line that Dovecot puts above the first Received header holds a tag like
    archive-queue+[sent=]<local>=<domain>[+ext]@<domain>. Lines further down come from the sender and are
    ignored. Mail without a valid tag is still archived, under _unassigned.
    """
    head = re.split(rb"\r?\n\r?\n", raw, maxsplit=1)[0]
    top = re.split(rb"(?im)^Received:", head, maxsplit=1)[0]
    # A sender could add X-Spam too, but would only file their own message under Junk.
    folder = "Junk" if re.search(rb"(?im)^X-Spam:[ \t]*Yes[ \t]*\r?$", head) else "INBOX"
    m = re.search(rb"(?im)^Delivered-To:\s*<?[^+\s@]+\+(sent=)?([^+\s@]+)(?:\+[^\s@]*)?@", top)
    if m:
        local, _, domain = m[2].decode("ascii", "replace").lower().rpartition("=")
        user = f"{local}@{domain}"
        if re.fullmatch(r"[a-z0-9_][a-z0-9._=-]*@[a-z0-9][a-z0-9.-]*", user):
            return user, "Sent" if m[1] else folder
    return UNASSIGNED, folder


def make_mailboxes(root, user):
    """Create the user's folders, so the archive lists all of them even before the first message."""
    box = Path(root) / "maildir" / user / "Maildir"
    for folder in (box, box / ".Sent", box / ".Junk"):
        for sub in ("cur", "new", "tmp"):
            make_dirs(folder / sub)
    return box


class Store:
    def __init__(self, root):
        self.root = Path(root)
        make_dirs(self.root / "tmp")
        self._lock = open(self.root / "lock", "w")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one puller at a time
        except OSError:
            self._lock.close()
            raise
        for leftover in (self.root / "tmp").iterdir():
            leftover.unlink()
        self.db = sqlite3.connect(self.root / "puller.db")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA synchronous = EXTRA")
        self.db.execute("""CREATE TABLE IF NOT EXISTS messages (
            uidvalidity INTEGER NOT NULL, uid INTEGER NOT NULL,
            user TEXT NOT NULL, folder TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL,
            received_at INTEGER NOT NULL, archived_at INTEGER NOT NULL, path TEXT NOT NULL,
            PRIMARY KEY (uidvalidity, uid))""")
        self.db.commit()

    def close(self):
        self.db.close()
        self._lock.close()

    def find(self, uidvalidity, uid):
        """The index row, but only if its file is present and intact."""
        row = self.db.execute("SELECT * FROM messages WHERE uidvalidity = ? AND uid = ?",
                              (uidvalidity, uid)).fetchone()
        return row if row and file_sha256(self.root / row["path"]) == row["sha256"] else None

    def add(self, uidvalidity, uid, raw, received_at):
        """Write the message durably, check what is on disk, then index it. Safe to repeat."""
        user, folder = classify(raw)
        sha = hashlib.sha256(raw).hexdigest()
        month = time.strftime("%Y/%m", time.gmtime(received_at))
        rel = Path("eml") / user / month / f"{sha}-{uid}.eml"
        path = self.root / rel
        if file_sha256(path) != sha:
            make_dirs(path.parent)
            tmp = self.root / "tmp" / f"{uidvalidity}-{uid}"
            try:
                with open(tmp, "wb") as f:
                    f.write(raw)
                    f.flush()
                    os.fchmod(f.fileno(), 0o440)
                    os.utime(f.fileno(), (received_at, received_at))  # Dovecot shows mtime as the arrival date
                    os.fsync(f.fileno())
                checkpoint("temp file written")
                os.replace(tmp, path)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            checkpoint("renamed")
        fsync_dir(path.parent)
        if file_sha256(path) != sha:
            raise OSError(f"{rel} does not match the received message after writing")
        checkpoint("verified")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO messages VALUES (?,?,?,?,?,?,?,?,?)",
                            (uidvalidity, uid, user, folder, sha, len(raw), received_at, int(time.time()), str(rel)))
        checkpoint("indexed")
        return self.find(uidvalidity, uid)

    def publish(self, row):
        """Make the message visible to Dovecot. Safe to repeat."""
        box = make_mailboxes(self.root, row["user"])
        if row["folder"] != "INBOX":
            box /= "." + row["folder"]
        name = f"{row['received_at']}.{row['sha256'][:32]}_{row['uidvalidity']}_{row['uid']}.lan:2,S"
        source, link = self.root / row["path"], box / "cur" / name
        try:
            os.link(source, link)
        except FileExistsError:
            if not os.path.samefile(source, link):  # the .eml was replaced after damage
                link.unlink()
                os.link(source, link)
        fsync_dir(link.parent)
        checkpoint("published")


if __name__ == "__main__":  # python3 store.py <root> <user>
    os.umask(0o027)
    make_mailboxes(sys.argv[1], sys.argv[2])
