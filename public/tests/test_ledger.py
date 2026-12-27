"""Ledger tests with a fake doveadm. The full path is covered by tests/e2e/public.sh."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import ledger  # noqa: E402

QUEUE = "archive-queue@example.test"


def save(user, session, uid, msgid="<m@x>", box="INBOX", via="lmtp"):
    return (f"2026-12-27T18:00:00.1+00:00 mail dovecot: {via}({user})<12><{session}>: Mailbox {box}: save: "
            f"box={box}, uid={uid}, msgid={msgid}, size=9\n")


def sent(qid, to, session):
    return (f"2026-12-27T18:00:00.1+00:00 mail postfix/lmtp[3]: {qid}: to=<{to}>, relay=x[y], delay=0, "
            f"dsn=2.0.0, status=sent (250 2.0.0 <{to}> {session} Saved)\n")


class LedgerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "mail.log"
        self.log.write_text("")
        self.db = ledger.open_db(Path(tmp.name) / "ledger.db"); self.addCleanup(self.db.close)
        self.mail = {}      # (user, box) -> {uid: guid}
        self.marked = set()
        self.fail_expunge = False
        for name, new in {"LOG": str(self.log), "doveadm": self.doveadm}.items():
            p = mock.patch.object(ledger, name, new); p.start(); self.addCleanup(p.stop)

    def doveadm(self, *a):
        user, box = a[a.index("-u") + 1], a[a.index("mailbox") + 1]
        mails = self.mail.get((user, box), {})
        hits = {u: g for u, g in mails.items() if "KEYWORD" not in a or g in self.marked}
        if "uid" in a: hits = {u: g for u, g in hits.items() if str(u) in a[a.index("uid") + 1].split(",")}
        if "expunge" in a:
            if self.fail_expunge: raise RuntimeError("stopped")
            for u in hits: del mails[u]
        return "uid\tguid\n" + "".join(f"{u}\t{g}\n" for u, g in hits.items())

    def deliver(self, n, record_queue=True):
        """One message for alice plus its queue copy."""
        self.mail.setdefault(("alice@example.test", "INBOX"), {})[n] = f"a{n}"
        self.mail.setdefault((QUEUE, "INBOX"), {})[n] = f"q{n}"
        with open(self.log, "a") as f:
            f.write(save("alice@example.test", f"SA{n}", n) + sent(f"QID{n}", "alice@example.test", f"SA{n}"))
            if record_queue:
                f.write(save(QUEUE, f"SQ{n}", n) + sent(f"QID{n}", "archive-queue+alice=example.test@example.test", f"SQ{n}"))

    def step(self):
        ledger.read_log(self.db); ledger.pin_guids(self.db); ledger.process_marks(self.db)

    def listed(self):
        return [r[2] for r in self.db.execute(ledger.ARCHIVED)]

    def test_only_marked_mail_is_listed_and_removed(self):
        self.deliver(1); self.deliver(2); self.marked = {"q1"}
        self.step()
        self.assertEqual(self.listed(), ["a1"])
        self.assertEqual(self.mail[(QUEUE, "INBOX")], {2: "q2"})

    def test_lost_log_line_keeps_the_inbox_copy(self):
        self.deliver(1); self.deliver(2, record_queue=False); self.marked = {"q1", "q2"}
        self.step()
        self.assertEqual(self.listed(), ["a1"])
        self.assertEqual(self.mail[(QUEUE, "INBOX")], {})
        self.assertEqual(ledger.status(self.db)["confirmed_without_record"], 1)

    def test_recorded_before_removed(self):
        self.deliver(1); self.marked = {"q1"}; self.fail_expunge = True
        with self.assertRaises(RuntimeError): self.step()
        self.assertEqual((self.listed(), self.mail[(QUEUE, "INBOX")]), (["a1"], {1: "q1"}))
        self.fail_expunge = False
        self.step()
        self.assertEqual((self.listed(), self.mail[(QUEUE, "INBOX")]), (["a1"], {}))

    def test_rotation_and_half_written_lines(self):
        self.deliver(1); ledger.read_log(self.db)
        self.deliver(2)
        os.rename(self.log, str(self.log) + ".1"); self.log.write_text("")
        self.deliver(3)
        full = self.log.read_text(); self.log.write_text(full[:-10])
        self.marked = {"q1", "q2", "q3"}
        ledger.read_log(self.db); self.log.write_text(full)
        self.step()
        self.assertEqual(self.listed(), ["a1", "a2", "a3"])

    def test_sent_folder_matches_by_message_id_and_person(self):
        self.mail = {("alice@example.test", "Sent"): {5: "s5", 6: "s6"}, ("bob@example.test", "Sent"): {5: "b5"}, (QUEUE, "INBOX"): {1: "q1"}}
        self.marked = {"q1"}
        self.log.write_text(save("alice@example.test", "I1", 5, "<out@x>", "Sent", "imap") + save("alice@example.test", "I2", 6, "<other@x>", "Sent", "imap")
                            + save("bob@example.test", "I3", 5, "<out@x>", "Sent", "imap") + save(QUEUE, "SQ1", 1, "<out@x>")
                            + sent("Q1", "archive-queue+sent=alice=example.test@example.test", "SQ1"))
        self.step()
        self.assertEqual(self.listed(), ["s5"])

    def test_message_id_cannot_forge_a_log_entry(self):
        evil = "<x>, size=1: save: box=INBOX, uid=99, msgid=<y>"
        self.assertEqual(ledger.SAVE.match(save("alice@example.test", "S", 7, evil).rstrip("\n"))[5], "7")


if __name__ == "__main__":
    unittest.main()
