"""Puller tests against a small in-memory IMAP server. The crash tests really kill the process."""
import errno
import hashlib
import imaplib
import os
import re
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import puller  # noqa: E402
import store as archive  # noqa: E402

CHECKPOINTS = ["fetched", "temp file written", "renamed", "verified", "indexed", "published", "marked"]


def message(tag, body=b"hello", extra=b""):
    top = b"Return-Path: <x@example.org>\r\n"
    if tag:
        top += b"Delivered-To: archive-queue+" + tag + b"@example.test\r\n"
    return top + b"Received: from mail\r\n\tby mail with LMTP\r\n" + extra + b"Subject: t\r\n\r\n" + body + b"\r\n"


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        srv, w = self.server, self.wfile.write
        w(b"* PREAUTH ready\r\n")
        for line in self.rfile:
            tag, cmd = line.strip().split(b" ", 1)
            up = cmd.upper()
            if up == b"CAPABILITY":
                w(b"* CAPABILITY IMAP4rev1\r\n")
            elif up.startswith(b"SELECT"):
                w(b"* %d EXISTS\r\n* OK [UIDVALIDITY %d] ok\r\n" % (len(srv.mail), srv.validity))
            elif up.startswith(b"UID SEARCH"):
                assert b"UNKEYWORD $ARCHIVED" in up
                w(b"* SEARCH " + b" ".join(b"%d" % u for u in srv.mail if u not in srv.marked) + b"\r\n")
            elif up.startswith(b"UID FETCH"):
                assert b"BODY.PEEK[]" in up
                uid = int(cmd.split()[2]); raw = srv.mail[uid]; srv.fetches += 1
                size = len(raw) + (7 if uid in srv.wrong_size else 0)
                w(b'* 1 FETCH (UID %d INTERNALDATE "27-Dec-2026 14:00:00 +0000" RFC822.SIZE %d BODY[] {%d}\r\n'
                  % (uid, size, len(raw)) + raw + b")\r\n")
            elif up.startswith(b"UID STORE"):
                uid = int(cmd.split()[2])
                if srv.on_mark:
                    srv.on_mark(uid)
                if srv.keeps_marks:
                    srv.marked.append(uid)
                w(b"* 1 FETCH (UID %d FLAGS (%s))\r\n" % (uid, b"$Archived" if srv.keeps_marks else b""))
            elif up == b"LOGOUT":
                w(b"* BYE bye\r\n" + tag + b" OK done\r\n")
                return
            w(tag + b" OK done\r\n")


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.mail, self.marked, self.wrong_size = {}, [], set()
        self.validity, self.fetches, self.keeps_marks, self.on_mark = 77, 0, True, None
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()


class Base(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "archive"

    def pull(self):
        """One pass in this process."""
        s = archive.Store(self.root)
        imap = imaplib.IMAP4("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            return puller.run_once(imap, s)
        finally:
            imap.shutdown()
            s.close()

    def pull_and_kill_at(self, point, nth=1):
        """One pass in a child process that kills itself with SIGKILL at the nth hit of a checkpoint."""
        code = f"""
import imaplib, os, signal, sys
sys.path.insert(0, {str(HERE.parent)!r})
import puller, store
hits = 0
def die(name):
    global hits
    if name == {point!r}:
        hits += 1
        if hits == {nth}: os.kill(os.getpid(), signal.SIGKILL)
store.checkpoint = die
puller.run_once(imaplib.IMAP4("127.0.0.1", {self.server.server_address[1]}, timeout=10), store.Store({str(self.root)!r}))
"""
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, -signal.SIGKILL, f"checkpoint {point!r} was not reached: {r.stderr}")

    def archived(self):
        """SHA-256 of every .eml, checking that each file name matches its content."""
        out = []
        for p in (self.root / "eml").rglob("*.eml"):
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            self.assertTrue(p.name.startswith(sha), f"{p.name} is damaged")
            out.append(sha)
        return sorted(out)

    def expected(self):
        return sorted(hashlib.sha256(r).hexdigest() for r in self.server.mail.values())

    def view(self):
        return sorted(p for p in (self.root / "maildir").rglob("cur/*"))


class PullTests(Base):
    def test_archives_and_marks(self):
        self.server.mail = {1: message(b"alice=example.test"), 2: message(b"sent=alice=example.test", b"\x00\xff8bit"),
                            3: message(b"bob=example.test+shop")}
        self.assertEqual(self.pull(), (3, 0))
        self.assertEqual(self.archived(), self.expected())
        self.assertEqual(self.server.marked, [1, 2, 3])
        folders = sorted(str(p.parent.relative_to(self.root / "maildir")) for p in self.view())
        self.assertEqual(folders, ["alice@example.test/Maildir/.Sent/cur", "alice@example.test/Maildir/cur",
                                   "bob@example.test/Maildir/cur"])
        self.assertEqual({int(p.stat().st_mtime) for p in self.view()}, {1798380000})
        self.assertTrue(list((self.root / "eml/alice@example.test/2026/12").glob("*-1.eml")))
        self.assertEqual(self.pull(), (0, 0))

    def test_only_marks_after_a_verified_copy_exists(self):
        self.server.mail = {u: message(b"alice=example.test", b"%d" % u) for u in range(1, 6)}
        early = []

        def on_mark(uid):
            sha = hashlib.sha256(self.server.mail[uid]).hexdigest()
            if sha not in self.archived():
                early.append(uid)
        self.server.on_mark = on_mark
        self.pull()
        self.assertEqual((early, len(self.server.marked)), ([], 5))

    def test_size_mismatch_stays_queued_and_does_not_block_others(self):
        self.server.mail = {1: message(b"alice=example.test"), 2: message(b"bob=example.test")}
        self.server.wrong_size = {1}
        self.assertEqual(self.pull(), (1, 1))
        self.assertEqual(self.server.marked, [2])

    def test_lost_mark_is_reported(self):
        self.server.mail = {1: message(b"alice=example.test")}
        self.server.keeps_marks = False
        self.assertEqual(self.pull(), (0, 1))

    def test_disk_full_marks_nothing(self):
        self.server.mail = {1: message(b"alice=example.test")}
        for target in ("os.replace", "os.fsync", "os.link"):
            real = getattr(os, target[3:])

            def full(*a, real=real, **k):
                raise OSError(errno.ENOSPC, "No space left on device")
            with self.subTest(target), mock.patch(target, full), self.assertRaises(OSError):
                self.pull()
            self.assertEqual(self.server.marked, [])
        self.assertEqual(self.pull(), (1, 0))
        self.assertEqual(self.archived(), self.expected())

    def test_damaged_archive_file_is_fetched_again(self):
        self.server.mail = {1: message(b"alice=example.test")}
        self.pull()
        path = next((self.root / "eml").rglob("*.eml"))
        path.chmod(0o640)
        path.write_bytes(b"damaged")
        self.server.marked.clear()
        self.assertEqual(self.pull(), (1, 0))
        self.assertEqual(self.archived(), self.expected())
        self.assertEqual([p.read_bytes() for p in self.view()], [self.server.mail[1]])

    def test_new_uidvalidity_archives_again(self):
        self.server.mail = {1: message(b"alice=example.test", b"one")}
        self.pull()
        self.server.validity, self.server.marked = 78, []
        self.server.mail = {1: message(b"alice=example.test", b"other")}
        self.assertEqual(self.pull(), (1, 0))
        self.assertEqual(len(self.archived()), 2)

    def test_durable_before_marked(self):
        """The order that survives a power cut: file, rename, directory, index, then mark."""
        self.server.mail = {1: message(b"alice=example.test")}
        events = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd):
            events.append(("fsync", os.path.basename(os.readlink(f"/proc/self/fd/{fd}"))))
            real_fsync(fd)

        def replace(a, b):
            events.append(("rename", ""))
            real_replace(a, b)
        self.server.on_mark = lambda uid: events.append(("mark", ""))
        with mock.patch("os.fsync", fsync), mock.patch("os.replace", replace), \
                mock.patch("store.checkpoint", lambda n: events.append(("point", n))):
            self.pull()
        order = [events.index(e) for e in [("fsync", "77-1"), ("rename", ""), ("fsync", "12"), ("point", "verified"),
                                           ("point", "indexed"), ("fsync", "cur"), ("mark", "")]
                 if e != ("fsync", "12")]
        self.assertEqual(order, sorted(order))
        after_rename = events[events.index(("rename", "")):events.index(("point", "verified"))]
        self.assertIn(("fsync", "12"), after_rename)

    def test_second_puller_is_refused(self):
        s = archive.Store(self.root)
        self.addCleanup(s.close)
        with self.assertRaises(BlockingIOError):
            archive.Store(self.root)


class CrashTests(Base):
    def test_kill_after_every_step(self):
        for point in CHECKPOINTS:
            for nth in (1, 2):
                with self.subTest(point=point, message=nth):
                    self.setUp()
                    self.server.mail = {1: message(b"alice=example.test", b"one"), 2: message(b"bob=example.test", b"two")}
                    self.pull_and_kill_at(point, nth)
                    for uid in self.server.marked:  # whatever is confirmed must already be safe
                        self.assertIn(hashlib.sha256(self.server.mail[uid]).hexdigest(), self.archived())
                    self.pull()
                    self.assertEqual(self.archived(), self.expected())
                    self.assertEqual(sorted(self.server.marked), [1, 2])
                    self.assertEqual(len(self.view()), 2)
                    self.assertEqual(list((self.root / "tmp").iterdir()), [])


class OwnerTests(unittest.TestCase):
    def test_owner(self):
        for tag, want in {
            b"alice=example.test": ("alice@example.test", "INBOX"),
            b"sent=alice=example.test": ("alice@example.test", "Sent"),
            b"Alice=Example.test+shop": ("alice@example.test", "INBOX"),
            b"..=example.test": (archive.UNASSIGNED, "INBOX"),
            b"a/../b=example.test": (archive.UNASSIGNED, "INBOX"),
            b"noequals": (archive.UNASSIGNED, "INBOX"),
            None: (archive.UNASSIGNED, "INBOX"),
        }.items():
            with self.subTest(tag):
                self.assertEqual(archive.classify(message(tag)), want)

    def test_spam_goes_to_junk(self):
        spam = b"X-Spam: Yes\r\n"
        self.assertEqual(archive.classify(message(b"alice=example.test", extra=spam)), ("alice@example.test", "Junk"))
        self.assertEqual(archive.classify(message(b"sent=alice=example.test", extra=spam))[1], "Sent")
        self.assertEqual(archive.classify(message(b"alice=example.test", body=b"\r\n" + spam))[1], "INBOX")

    def test_header_from_the_sender_is_ignored(self):
        forged = b"Delivered-To: archive-queue+bob=example.test@example.test\r\n"
        self.assertEqual(archive.classify(message(None, extra=forged))[0], archive.UNASSIGNED)
        self.assertEqual(archive.classify(message(b"alice=example.test", extra=forged))[0], "alice@example.test")


if __name__ == "__main__":
    unittest.main()
