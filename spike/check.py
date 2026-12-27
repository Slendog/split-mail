#!/usr/bin/env python3
"""Spike checks for the split mail design. Run up.sh first. Test data only.

Usage: check.py <run-dir given to up.sh>"""
import hashlib, http.cookiejar, imaplib, os, re, smtplib, ssl, subprocess, sys, time, urllib.parse, urllib.request, uuid

VPS, LAN, NET = "splitmail-spike-vps", "splitmail-spike-lan", "splitmail-spike"
DOM = "example.test"
PW = dict(line.rstrip("\n").split("=", 1) for line in
          open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "test-passwords.local")))
RUNDIR = sys.argv[1]
results = []


def ok(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""), flush=True)


def info(msg):
    print(f"info  {msg}", flush=True)


def ex(box, cmd, stdin=None):
    r = subprocess.run(["docker", "exec", "-i", box, "bash", "-c", cmd], input=stdin, capture_output=True)
    return r.returncode, (r.stdout + r.stderr).decode(errors="replace")


def ip(box):
    return subprocess.check_output(["docker", "inspect", "-f",
        "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", box], text=True).strip()


def login(user, password=None):
    ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    m = imaplib.IMAP4_SSL(VIP, 993, ssl_context=ctx, timeout=60)
    m.login(f"{user}@{DOM}", password or PW[user])
    return m


def send(rcpts, mid, subject="s", body="b", sender="ext@example.org"):
    s = smtplib.SMTP(VIP, 25, local_hostname="client.example.org", timeout=40)
    s.sendmail(sender, rcpts, (f"From: {sender}\r\nTo: undisclosed\r\nMessage-ID: <{mid}>\r\n"
                               f"Subject: {subject}\r\n\r\n{body}\r\n").encode())
    s.quit()


def submit(user, rcpts, mid):
    ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    s = smtplib.SMTP_SSL(VIP, 465, local_hostname="client.example.org", context=ctx, timeout=40)
    s.login(f"{user}@{DOM}", PW[user])
    s.sendmail(f"{user}@{DOM}", rcpts, (f"From: {user}@{DOM}\r\nTo: x\r\nMessage-ID: <{mid}>\r\n"
                                        "Subject: sent\r\n\r\nb\r\n").encode())
    s.quit()


def settle():
    for _ in range(60):
        if "empty" in ex(VPS, "postqueue -p")[1]:
            time.sleep(0.3); return
        time.sleep(0.5)
    info("postfix queue did not drain: " + ex(VPS, "postqueue -p")[1])


def messages(user, box="INBOX"):
    """[(uid, raw bytes)]"""
    m = login(user); m.select(f'"{box}"', readonly=True)
    _, d = m.uid("FETCH", "1:*", "(UID BODY.PEEK[])")
    out = [(int(re.search(rb"UID (\d+)", p[0])[1]), p[1]) for p in d if isinstance(p, tuple)]
    m.logout(); return out


def mid_of(raw):
    return re.search(rb"(?mi)^Message-ID: <(.*?)>", raw)[1].decode()


def tag_of(raw):
    m = re.search(rb"(?mi)^Delivered-To: (\S+)", raw)
    return m[1].decode() if m else None


def queue_id(raw):
    m = re.search(rb"by mail\.example\.test \(Postfix\) with \S+ id (\w+)", raw)
    return m[1].decode() if m else None


def bcc_cases(label):
    run = uuid.uuid4().hex[:8]
    cases = {
        "one recipient": (["alice"], ["alice"]),
        "two recipients": (["alice", "bob"], ["alice", "bob"]),
        "alias": (["al"], ["alice"]),
        "alias to two people": (["team"], ["alice", "bob"]),
        "alias plus same person": (["al", "alice"], ["alice"]),
        "plus address": (["alice+shop"], ["alice"]),
    }
    for i, (r, _) in enumerate(cases.values()):
        send([f"{x}@{DOM}" for x in r], f"bcc-{run}-{i}@t")
    settle()
    inbox = {u: [mid_of(r) for _, r in messages(u)] for u in ("alice", "bob")}
    queue = [(mid_of(r), tag_of(r)) for _, r in messages("archive-queue")]
    good = True
    for i, (name, (_, people)) in enumerate(cases.items()):
        mid = f"bcc-{run}-{i}@t"
        delivered = {u: inbox[u].count(mid) for u in inbox}
        tags = [t for q, t in queue if q == mid]
        copies = {u: sum(1 for t in tags if t and f"+{u}={DOM}" in t) for u in inbox}
        want = {u: int(u in people) for u in inbox}
        fine = delivered == want and copies == want and len(tags) == len(people)
        good &= fine
        info(f"{label}: {name}: inbox={delivered} queue={copies} {'ok' if fine else 'WRONG'}")
    return good


VIP = ip(VPS)
RUN = uuid.uuid4().hex[:8]
SUBJ, BODY, SNDR = f"SUBJ{RUN}", f"BODY{RUN}", f"sndr{RUN}@example.org"

print("== 1. Encryption with the public key only")
send([f"alice@{DOM}"], f"enc-{RUN}@t", SUBJ, BODY, SNDR); settle()
_, uids = ex(VPS, f"doveadm search -u alice@{DOM} mailbox INBOX all | wc -l")
rc, out = ex(VPS, f"doveadm fetch -u alice@{DOM} text mailbox INBOX all")
ok("server without the password finds the message but cannot decrypt it", int(uids.split()[-1]) >= 1 and rc != 0
   and BODY not in out and "/crypt/privkeys/" in out, out.strip()[-160:])
got = [r for _, r in messages("alice") if BODY.encode() in r]
ok("login reads the message", len(got) == 1)
try:
    login("alice", "wrong"); bad = True
except imaplib.IMAP4.error:
    bad = False
ok("wrong password refused", not bad)
m = login("alice")
m.append("Sent", None, None, f"Subject: {SUBJ}\r\nMessage-ID: <app-{RUN}@t>\r\n\r\n{BODY}\r\n".encode())

print("== 2. Leaks in files on the VPS (after a client has read, searched and sorted)")


def exercise():
    m = login("alice")
    for b in ("INBOX", "Sent"):
        m.select(b)
        m.fetch("1:*", "(ENVELOPE BODYSTRUCTURE BODY.PEEK[HEADER] PREVIEW)")
        m.search(None, "TEXT", BODY); m.search(None, "SUBJECT", SUBJ)
        m._simple_command("SORT", "(SUBJECT)", "UTF-8", "ALL"); m._simple_command("THREAD", "REFERENCES", "UTF-8", "ALL")
    m.logout()


def leaks():
    _, o = ex(VPS, f"grep -raoE '{SUBJ}|{BODY}|{SNDR}' / --exclude-dir=proc --exclude-dir=sys --exclude-dir=dev 2>/dev/null | sort | uniq -c")
    return [l.strip() for l in o.splitlines()]


exercise()
found = leaks()
for l in found: info(l)
ok("no subject, body or sender in mail storage", not [l for l in found if "/var/mail/" in l])
before = [u for u, _ in messages("alice")]
ex(VPS, "doveadm reload"); time.sleep(1)
ok("UIDs stay stable without index files", before == [u for u, _ in messages("alice")])

print("== 3. Archive copies per recipient")
ok("exactly one copy per person", bcc_cases("alias maps"))
submit("alice", [f"bob@{DOM}"], f"sub-{RUN}@t"); settle()
q = [tag_of(r) for _, r in messages("archive-queue") if mid_of(r) == f"sub-{RUN}@t"]
ok("submitted mail: one sent copy and one received copy", sorted(q) == sorted(
    [f"archive-queue+sent=alice={DOM}@{DOM}", f"archive-queue+bob={DOM}@{DOM}"]), str(q))

print("== 4. Expiry matching without the private key")
_, log = ex(VPS, "cat /var/log/mail/mail.log")
session = {}   # LMTP session -> (user, box, uid)
for u, s, b, uid in re.findall(r"lmtp\((\S+?)\)<\d+><(\S+?)>: Mailbox \S+: save: box=(.*?), uid=(\d+)", log):
    session[s] = (u, b, int(uid))
ledger = {}    # (user, postfix queue id) -> [(box, uid)]
for qid, s in re.findall(r"postfix/lmtp\[\d+\]: (\w+): to=.*? (\S+) Saved\)", log):
    if s in session:
        u, b, uid = session[s]; ledger.setdefault((u, qid), []).append((b, uid))
truth = [(uid, queue_id(r)) for uid, r in messages("alice")]
ok("mail log maps every inbox message to its Postfix queue ID",
   truth and all(ledger.get((f"alice@{DOM}", qid)) == [("INBOX", uid)] for uid, qid in truth), f"{len(truth)} messages")
queued = {(tag_of(r).split("+", 1)[1].rsplit("@", 1)[0], queue_id(r)) for _, r in messages("archive-queue") if tag_of(r)}
ok("queue copy carries the same person and queue ID", all((f"alice={DOM}", q) in queued or (f"alice+shop={DOM}", q) in queued
   or any(p.startswith(f"alice={DOM}") and i == q for p, i in queued) for _, q in truth))
victim = truth[0][0]
rc, o = ex(VPS, f"doveadm expunge -u alice@{DOM} mailbox INBOX uid {victim}")
ok("expunge by UID works without the password", rc == 0 and victim not in [u for u, _ in messages("alice")], o.strip()[:100])

print("== 5. Archive folder through the public login")
orig = [r for _, r in messages("archive-queue")][0]
word = f"needle{RUN}"
msg = orig.rstrip(b"\r\n") + f"\r\n{word} text\r\n".encode()
path = f"{RUNDIR}/archive/alice@{DOM}/Maildir/cur/{int(time.time())}.{hashlib.sha256(msg).hexdigest()}.lan:2,S"
with open(path, "wb") as f: f.write(msg)
os.chmod(path, 0o644)
arch = messages("alice", "Archive/INBOX")
ok("archived message reads back byte for byte", any(hashlib.sha256(r).digest() == hashlib.sha256(msg).digest() for _, r in arch), f"{len(arch)} messages")
m = login("alice"); typ, d = m.select('"Archive/INBOX"')
info(f"select says: {typ}, read-only={'READ-ONLY' in m.untagged_responses}")
_, d = m.search(None, "BODY", word); ok("body search finds it from the public login", d[0].split())
_, fts = ex(LAN, f"find /srv/index/alice@{DOM} -path '*flatcurve*' | head -3"); info("LAN search index: " + fts.replace("\n", " "))
tree = lambda: subprocess.check_output(f"cd {RUNDIR}/archive && find . | sort && find . -type f -exec sha256sum {{}} +", shell=True)
sha = tree()
attempts = {}
for name, call in {
    "delete": lambda: (m.store("1:*", "+FLAGS", "\\Deleted"), m.expunge()),
    "append": lambda: m.append('"Archive/INBOX"', None, None, b"Subject: x\r\n\r\nx\r\n"),
    "create": lambda: m.create('"Archive/New"'),
    "rename": lambda: m.rename('"Archive/INBOX"', '"Archive/Old"'),
    "move out": lambda: m.uid("MOVE", "1:*", "INBOX"),
}.items():
    try: attempts[name] = str(call())[:90]
    except imaplib.IMAP4.error as e: attempts[name] = "refused: " + str(e)[:80]
for k, v in attempts.items(): info(f"{k}: {v}")
after = messages("alice", "Archive/INBOX")
_, boxes = login("alice").list()
ok("archive unchanged after delete, append, create, rename and move attempts",
   [r for _, r in after] == [r for _, r in arch] and sha == tree() and not any(b"Archive/New" in b or b"Archive/Old" in b for b in boxes))
before = [u for u, _ in after]
with open(path.replace(".lan:2", "b.lan:2"), "wb") as f: f.write(msg.replace(b"needle", b"second"))
later = messages("alice", "Archive/INBOX")
ok("a newly archived file appears and old UIDs stay", len(later) == len(after) + 1 and [u for u, _ in later][:-1] == before)
_, o = ex(VPS, f"grep -ra '{word}' /var/mail /var/lib/dovecot /tmp 2>/dev/null | wc -l"); ok("archive text is not cached on the VPS", o.strip() == "0", o.strip())

print("== 6. LAN offline")
m = login("alice"); m.subscribe("Archive/INBOX"); m.logout()


def folders(m, cmd):
    m.untagged_responses = {}
    typ, _ = m._simple_command(*cmd)
    names = b" ".join(x for k in ("LIST", "LSUB") for x in m.untagged_responses.get(k, []))
    return typ, b"INBOX" in names.replace(b"Archive/INBOX", b""), b"Archive/INBOX" in names


def roundcube(label):
    """Log in through the web page and report which folders the mail view shows."""
    base = f"http://{ip('splitmail-spike-rc')}/"
    o = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    page = o.open(base, timeout=60).read().decode()
    token = re.search(r'name="_token" value="(.*?)"', page)[1]
    s = time.time()
    page = o.open(base + "?_task=login", urllib.parse.urlencode({"_task": "login", "_action": "login", "_token": token,
        "_user": f"alice@{DOM}", "_pass": PW["alice"]}).encode(), timeout=60).read().decode()
    if "_task=logout" not in page: page = o.open(base + "?_task=mail", timeout=60).read().decode()
    shown = {n: f'rel="{n}"' in page for n in ("INBOX", "Sent", "Archive/INBOX")}
    req = urllib.request.Request(base + "?_task=mail&_action=list&_mbox=INBOX&_remote=1&_unlock=1", headers={
        "X-Requested-With": "XMLHttpRequest", "X-Roundcube-Request": re.search(r'"request_token":"(.*?)"', page)[1]})
    r = o.open(req, timeout=60).read().decode()
    rows = r.count("add_message_row")
    info(f"{label}: Roundcube: {time.time() - s:.1f}s folders={shown} inbox messages={rows}")
    return shown, rows


LISTS = {"LIST": ("LIST", '""', '"*"'), "LSUB": ("LSUB", '""', '"*"'),
         "LIST SUBSCRIBED": ("LIST", "(SUBSCRIBED)", '""', '"*"'),
         "LIST %": ("LIST", '""', '"%"'), "LIST INBOX": ("LIST", '""', '"INBOX"'),
         "LIST RETURN SUBSCRIBED": ("LIST", '""', '"*"', "RETURN", "(SUBSCRIBED SPECIAL-USE)")}


def listing(label):
    res = {}
    for n, c in LISTS.items():
        m = login("alice"); s = time.time(); r = res[n] = folders(m, c)
        info(f"{label}: {n}: {r[0]} {time.time() - s:.1f}s inbox={r[1]} archive={r[2]}")
    return res


up = listing("up")
ok("LAN up: LIST and LSUB both show Archive", all(up[n][0] == "OK" and up[n][2] for n in ("LIST", "LSUB")))
shown, rows = roundcube("up")
ok("LAN up: Roundcube shows INBOX and Archive", all(shown.values()) and rows > 0)


def timed(label):
    t = {}
    def step(n, f):
        s = time.time()
        try: r = f()[0]
        except Exception as e: r = type(e).__name__ + ": " + str(e)[:60]
        t[n] = time.time() - s; info(f"{label}: {n}: {t[n]:.1f}s {r}"); return r
    box = {}
    def lg(): box["m"] = login("alice"); return ("OK",)
    a = step("login", lg); b = step("select INBOX", lambda: box["m"].select("INBOX"))
    c = step("fetch", lambda: box["m"].fetch("1:*", "(BODY.PEEK[])"));     step("select Archive", lambda: box["m"].select('"Archive/INBOX"'))
    d = step("INBOX again", lambda: box["m"].select("INBOX"))
    return a == b == c == d == "OK" and t["login"] + t["select INBOX"] + t["fetch"] < 5


subprocess.run(["docker", "pause", LAN], capture_output=True)
try:
    ok("INBOX usable while the LAN host hangs", timed("host hangs"))
    down = listing("host hangs")
    ok("LAN down: LSUB still succeeds and shows Archive", down["LSUB"][0] == "OK" and down["LSUB"][2])
    if down["LIST"][0] != "OK":
        print("LIMIT LAN down: plain LIST answers NO. Apps that ignore LSUB may show a folder error (see docs/spike.md)")
    shown, rows = roundcube("host hangs")
    ok("LAN down: Roundcube still shows folders and inbox messages", shown["INBOX"] and shown["Sent"] and rows > 0)
    send([f"alice@{DOM}"], f"off-{RUN}@t"); settle()
    ok("mail still arrives while the LAN is down", any(mid_of(r) == f"off-{RUN}@t" for _, r in messages("alice")))
finally:
    subprocess.run(["docker", "unpause", LAN], capture_output=True)
subprocess.run(["docker", "network", "disconnect", NET, LAN], check=True)
try: ok("INBOX usable while the LAN is unreachable", timed("unreachable"))
finally: subprocess.run(["docker", "network", "connect", NET, LAN], check=True)

print("== 7. Accounts from DMS files")
new = PW["alice_new"]
wrap = lambda p: hashlib.sha256(p.encode()).hexdigest()
key = f"{RUNDIR}/crypt/alice@{DOM}.key"
subprocess.run(["openssl", "pkcs8", "-topk8", "-v2", "aes-256-cbc", "-iter", "100000", "-in", key, "-passin",
    "pass:" + wrap(PW["alice"]), "-passout", "pass:" + wrap(new), "-out", key + ".new"], check=True)
os.chmod(key + ".new", 0o644); os.replace(key + ".new", key)
hashed = subprocess.check_output(["openssl", "passwd", "-6", new], text=True).strip()
acc = f"{RUNDIR}/dms/postfix-accounts.cf"
text = re.sub(rf"(?m)^alice@{DOM}\|.*$", lambda _: f"alice@{DOM}|{{SHA512-CRYPT}}{hashed}", open(acc).read())
open(acc, "w").write(text)
old, PW["alice"] = PW["alice"], new
count = 0
for _ in range(30):
    try: count = len(messages("alice")); break
    except imaplib.IMAP4.error: time.sleep(1)
ok("changed password (re-wrapped key) reads old mail, picked up without restart", count > 0, f"{count} messages")
try: login("alice", old); refused = False
except imaplib.IMAP4.error: refused = True
ok("old password refused", refused)
subprocess.run(["docker", "restart", VPS], capture_output=True, check=True); VIP = ip(VPS)
for _ in range(60):
    try: n = len(messages("alice")); break
    except (OSError, imaplib.IMAP4.error): n = 0; time.sleep(1)
ok("still works after a container restart", n == count, f"{n} messages")

print(f"\n{sum(results)} of {len(results)} checks passed")
sys.exit(not all(results))
