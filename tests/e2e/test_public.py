"""End-to-end checks of the public side. Started by public.sh, which also sets the environment."""
import hashlib, http.cookiejar, imaplib, json, os, re, secrets, smtplib, ssl, subprocess, sys, time, urllib.parse, urllib.request

REPO, DIR = sys.argv[1:3]
DOM, HOST, VPS = "example.test", "mail.example.test", "10.98.0.2"
PW = {u: f"{u} %{{user}} {secrets.token_hex(8)}" for u in ("alice", "bob", "archive-queue")}
CTX = ssl.create_default_context(cafile=f"{DIR}/ca.pem")
MARK = secrets.token_hex(4)
results = []
START = time.time()
with open(f"{DIR}/queue_password", "w") as f: f.write(PW["archive-queue"] + "\n")


def ok(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not cond else ""), flush=True)


def section(name):
    print(f"== {name} ({time.time() - START:.0f}s)", flush=True)


def compose(*a, stdin=None):
    r = subprocess.run(["docker", "compose", *a], input=stdin, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def ex(cmd):
    return compose("exec", "-T", "mailserver", "bash", "-c", cmd)[1]


def script(name, user, *lines):
    r = subprocess.run([f"{REPO}/scripts/{name}", f"{user}@{DOM}"], input="".join(l + "\n" for l in lines), capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


class TLS(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        import socket
        return self.context.wrap_socket(socket.create_connection((VPS, port), timeout), server_hostname=HOST)


class IMAP(imaplib.IMAP4_SSL):
    def _create_socket(self, timeout):
        import socket
        return self.ssl_context.wrap_socket(socket.create_connection((VPS, 993), 30), server_hostname=HOST)


def login(user, password=None, check=True):
    m = IMAP(HOST, 993, ssl_context=CTX)
    if m._simple_command("LOGIN", f"{user}@{DOM}", m._quote(password or PW[user]))[0] == "OK":
        m.state = "AUTH"
    elif check:
        raise imaplib.IMAP4.error("login refused")
    return m


def try_login(user, password=None):
    try:
        m = IMAP(HOST, 993, ssl_context=CTX)
        return m._simple_command("LOGIN", f"{user}@{DOM}", m._quote(password or PW[user]))[0] == "OK"
    except imaplib.IMAP4.error:
        return False


def build(mid, frm, subject="s", body="b"):
    return (f"From: {frm}\r\nTo: x@{DOM}\r\nDate: Sun, 27 Dec 2026 12:00:00 +0000\r\nMessage-ID: <{mid}>\r\n"
            f"Subject: {subject}\r\n\r\n{body}\r\n").encode()


def receive(to, mid, **kw):
    """Mail from the internet. Returns the refused recipients, or the final error."""
    s = smtplib.SMTP(VPS, 25, local_hostname="client.example.org", timeout=40)
    try:
        return s.sendmail("ext@client.test", to, build(mid, "ext@client.test", **kw))
    except smtplib.SMTPException as e:
        return e
    finally:
        s.close()


def submit(user, frm, to, mid):
    s = TLS(HOST, 465, local_hostname="client.example.org", context=CTX, timeout=40)
    try:
        s.login(f"{user}@{DOM}", PW[user])
        return s.sendmail(frm, to, build(mid, frm))
    except smtplib.SMTPException as e:
        return e
    finally:
        s.close()


def settle():
    for _ in range(60):
        if "is empty" in ex("postqueue -p"):
            break
        time.sleep(0.5)


def boxes(user):
    """{message id: [folder, ...]} plus raw messages"""
    m, where, raw = login(user), {}, {}
    for box in ("INBOX", "Junk", "Sent"):
        if m.select(box, readonly=True)[0] != "OK": continue
        for part in m.uid("FETCH", "1:*", "(BODY.PEEK[])")[1]:
            if isinstance(part, tuple):
                mid = re.search(rb"(?mi)^Message-ID: <(.*?)>", part[1])[1].decode()
                where.setdefault(mid, []).append(box); raw[mid] = part[1]
    m.logout()
    return where, raw


def queue():
    """{message id: [tags]} read with the puller's address, straight from the server side"""
    out = ex(f"doveadm -f tab fetch -u archive-queue@{DOM} 'uid flags' mailbox INBOX all | tail -n +2")
    return [l for l in out.splitlines() if l.strip()]


def pull():
    return compose("--profile", "manual", "run", "--rm", "-T", "puller")[1]


def archived():
    """{message id: [(user, folder)]} from the archive the puller wrote"""
    out = {}
    for d, _, files in os.walk(f"{DIR}/archive/maildir"):
        for f in files:
            mid = re.search(rb"(?mi)^Message-ID: <(.*?)>", open(f"{d}/{f}", "rb").read())[1].decode()
            p = d.split("/maildir/")[1].split("/")
            out.setdefault(mid, []).append((p[0].split("@")[0], p[2].lstrip(".") if p[2] != "cur" else "INBOX"))
    return {k: sorted(v) for k, v in out.items()}


def ledger_wait(n, seconds=40):
    for _ in range(seconds):
        s = json.loads(ex("python3 /opt/split-mail/ledger.py status").strip().splitlines()[-1])
        if s["confirmed"] >= n and not queue(): return s
        time.sleep(1)
    return s


# The test client has no DNS name and is on no block list, so switch off the checks that need real DNS.
RSPAMD = """cd /etc/rspamd/override.d; for m in hfilter rbl dmarc spf; do echo 'enabled = false;' > $m.conf; done
grep -q gtube options.inc || echo 'gtube_patterns = "all";' >> options.inc; supervisorctl signal SIGHUP rspamd"""

section("Accounts")
ok("a user cannot be created before the archive queue", script("add-user.sh", "alice", PW["alice"])[0] != 0)
r = script("add-user.sh", "archive-queue", PW["archive-queue"]); ok("create the archive queue", r[0] == 0, r[1])
if r[0]: sys.exit("cannot continue")
for _ in range(60):
    if all(f":{p} " in ex("ss -ltn") for p in (25, 465, 993, 11332)): break
    time.sleep(1)
for jail in ("dovecot", "postfix"): ex(f"fail2ban-client set {jail} addignoreip 10.98.0.1")
ex(RSPAMD)
ok("a short password is refused", script("add-user.sh", "alice", "short")[0] != 0)
for u in ("alice", "bob"):
    r = script("add-user.sh", u, PW[u]); ok(f"create {u}", r[0] == 0, r[1])
    if r[0]: sys.exit("cannot continue")
ok("a duplicate is refused", script("add-user.sh", "bob", PW["bob"])[0] != 0)
ex(f"printf 'al@{DOM} alice@{DOM}\\nteam@{DOM} alice@{DOM},bob@{DOM}\\n' >> /tmp/docker-mailserver/postfix-virtual.cf")
ex(f"setup config dkim domain {DOM}"); time.sleep(5)
ok("users can log in", try_login("alice") and try_login("bob"))
ok("the archive queue cannot be opened from another address", not try_login("archive-queue"))
m = login("alice"); names = str(m._simple_command("LSUB", '""', '"*"')) + str(m.untagged_responses)
ok("archive folders are already subscribed", all(f"Archive/{b}" in names for b in ("INBOX", "Sent", "Junk")), names[-300:])

section("Mail flow and abuse")
SUBJ, BODY = f"SUBJ{MARK}", f"BODY{MARK}"
ok("mail from the internet is accepted", receive([f"alice@{DOM}"], "in1@t", subject=SUBJ, body=BODY) == {})
ok("alias and list", receive([f"al@{DOM}", f"team@{DOM}"], "in2@t") == {})
spam = "XJS*C4JDBQADN1.NSBN3*2IDNEN*GTUBE-STANDARD-ANTI-UBE-TEST-EMAIL*C.34X"
ok("obvious spam is refused", isinstance(receive([f"alice@{DOM}"], "spam-reject@t", body=spam), smtplib.SMTPException))
receive([f"alice@{DOM}"], "spam-junk@t", body="Y" + spam[1:])
r = receive([f"archive-queue+alice={DOM}@{DOM}"], "forge@t")
ok("strangers cannot write to the archive queue", isinstance(r, smtplib.SMTPRecipientsRefused), str(r))
ok("not an open relay", isinstance(receive(["someone@example.com"], "relay@t"), smtplib.SMTPRecipientsRefused))
ok("a user sends mail", submit("alice", f"alice@{DOM}", [f"bob@{DOM}", f"alice@{DOM}"], "out1@t") == {})
ok("a user sends from their alias", submit("alice", f"al@{DOM}", [f"bob@{DOM}"], "out2@t") == {})
ok("a user cannot send as someone else", submit("alice", f"bob@{DOM}", [f"bob@{DOM}"], "spoof@t") != {})
ok("a user cannot write to the archive queue", submit("alice", f"alice@{DOM}", [f"archive-queue+bob={DOM}@{DOM}"], "forge2@t") != {})
m = login("alice"); m.append("Sent", "\\Seen", None, build("out1@t", f"alice@{DOM}")); m.logout()  # what a mail app does
settle()
where, raw = boxes("alice"); bob, bobraw = boxes("bob")
want = {"in1@t": ["INBOX"], "in2@t": ["INBOX"], "spam-junk@t": ["Junk"], "out1@t": ["INBOX", "Sent"]}
ok("alice has each message once, spam in Junk", where == want, str(where))
ok("bob has each message once", bob == {"in2@t": ["INBOX"], "out1@t": ["INBOX"], "out2@t": ["INBOX"]}, str(bob))
ok("sent mail is signed with DKIM", b"DKIM-Signature:" in bobraw["out1@t"] and f"d={DOM}".encode() in bobraw["out1@t"])

section("Archive and ledger")
n = len(queue()); log = pull()
want = {"in1@t": [("alice", "INBOX")], "in2@t": [("alice", "INBOX"), ("bob", "INBOX")], "spam-junk@t": [("alice", "Junk")],
        "out1@t": [("alice", "INBOX"), ("alice", "Sent"), ("bob", "INBOX")], "out2@t": [("alice", "Sent"), ("bob", "INBOX")]}
ok("the puller archives every message for the right person and folder", archived() == want, f"{archived()} {log[-400:]}")
s = ledger_wait(n)
ok("the VPS records the marks, then empties the queue", s["confirmed"] == n == 9 and not queue(), f"{n} {s} {queue()}")
ok("every mark was matched to the mail log", s["confirmed_without_record"] == 0 and s["guids_pending"] == 0, str(s))


def listed():
    return sorted(l.split("\t")[:3] for l in ex("python3 /opt/split-mail/ledger.py list").splitlines() if "\t" in l)


def mailboxes():
    out = []
    for u in ("alice", "bob"):
        for b in ("INBOX", "Junk", "Sent"):
            out += [[f"{u}@{DOM}", b, g] for g in ex(f"doveadm -f tab fetch -u {u}@{DOM} guid mailbox {b} all 2>/dev/null | tail -n +2").split()]
    return sorted(out)


ok("the ledger lists exactly the mailbox copies that are archived", listed() == mailboxes() and len(listed()) == 8, f"{listed()} / {mailboxes()}")
receive([f"alice@{DOM}"], "late@t"); settle(); time.sleep(7)
ok("a message the LAN has not archived is not listed", len(listed()) == 8 and len(mailboxes()) == 9)
ex("logrotate -f /etc/logrotate.d/maillog"); receive([f"alice@{DOM}"], "rotated@t"); settle(); pull(); s = ledger_wait(n + 2)
ok("matching survives log rotation", listed() == mailboxes() and s["confirmed_without_record"] == 0, f"{s}")

section("Webmail over HTTPS")
jar = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())


class Https(urllib.request.HTTPSHandler):
    def https_open(self, req):
        import http.client, socket
        class C(http.client.HTTPSConnection):
            def connect(self):
                self.sock = CTX.wrap_socket(socket.create_connection(("10.98.0.4", 443), 30), server_hostname=HOST)
        return self.do_open(C, req)


web = urllib.request.build_opener(Https, jar); BASE = f"https://{HOST}/"
token = lambda p: re.search(r'name="_token" value="(.*?)"', p)[1]
page = web.open(BASE, timeout=60).read().decode()
page = web.open(BASE + "?_task=login", urllib.parse.urlencode({"_task": "login", "_action": "login", "_token": token(page),
    "_user": f"alice@{DOM}", "_pass": PW["alice"]}).encode(), timeout=60).read().decode()
ok("Roundcube login shows the folders", all(f'rel="{b}"' in page for b in ("INBOX", "Sent", "Junk", "Archive/INBOX")), page[:200])
req = lambda p, d=None: web.open(urllib.request.Request(BASE + p, d, headers={"X-Requested-With": "XMLHttpRequest",
    "X-Roundcube-Request": re.search(r'"request_token":"(.*?)"', page)[1]}), timeout=60).read().decode()
ok("Roundcube shows the inbox", SUBJ in req("?_task=mail&_action=list&_mbox=INBOX&_remote=1"))
form = web.open(BASE + "?_task=mail&_action=compose", timeout=60).read().decode()
cid = re.search(r'name="_id" value="(.*?)"', form)[1]; ident = re.search(r'<option value="(\d+)"[^>]*>[^<]*alice@', form)[1]
web.open(BASE + "?_task=mail&_framed=1", urllib.parse.urlencode({"_token": token(form), "_task": "mail", "_action": "send", "_id": cid,
    "_from": ident, "_to": f"bob@{DOM}", "_subject": f"web{MARK}", "_message": "hi", "_store_target": "Sent"}).encode(), timeout=60).read()
settle(); sent = [i for i, r in boxes("alice")[1].items() if f"web{MARK}".encode() in r]; got = [i for i, r in boxes("bob")[1].items() if f"web{MARK}".encode() in r]
ok("Roundcube sends mail and stores it in Sent", len(sent) == 1 and sent == got, f"{sent} {got}")
subs = ex(f"cat /var/mail/{DOM}/alice/subscriptions").split()
ok("deliveries and webmail with the LAN offline keep the archive subscriptions", all(f"Archive/{b}" in subs for b in ("INBOX", "Sent", "Junk")), str(subs))
pull(); ledger_wait(n + 4)
ok("the Sent copy from Roundcube is matched too", listed() == mailboxes(), f"{listed()} / {mailboxes()}")

section("Archive online and offline")
hashed = subprocess.run(["openssl", "passwd", "-6", "-stdin"], input=PW["alice"], capture_output=True, text=True).stdout.strip()
open(f"{DIR}/lan/users", "w").write(f"alice@{DOM}:{{SHA512-CRYPT}}{hashed}\n")


def archive_state(online):
    for _ in range(40):
        if ("imapc" in ex("cat /run/split-mail/archive-state")) == online: return time.sleep(2)
        time.sleep(1)


def listing(m):
    m.untagged_responses = {}
    return m._simple_command("LIST", '""', '"*"')[0], b" ".join(m.untagged_responses.get("LIST", [])).decode()


m = login("alice"); typ, names = listing(m)
ok("LAN offline: all folders are listed", typ == "OK" and all(n in names for n in ('" INBOX', "Archive/INBOX", "Archive/Sent", "Archive/Junk")), f"{typ} {names}")
ok("LAN offline: archive folders refuse to open instead of looking empty",
   all(m._simple_command("SELECT", f'"Archive/{b}"')[0] == "NO" for b in ("INBOX", "Sent", "Junk")) and m.select("INBOX")[0] == "OK")
m.logout()
compose("--profile", "manual", "up", "-d", "lan"); archive_state(True)
m = login("alice"); typ = m.select('"Archive/INBOX"')[0]
found = m.search(None, "BODY", BODY)[1][0] if typ == "OK" else b""
count = {b: m.select(f'"Archive/{b}"')[1][0] for b in ("INBOX", "Sent", "Junk")}; m.logout()
have = [sum(("alice", b) in v for v in archived().values()) for b in ("INBOX", "Sent", "Junk")]
ok("the normal login shows and searches the LAN archive", found.split() and [int(count[b] or -1) for b in count] == have, f"{count} {have} {found}")
m = login("alice"); compose("--profile", "manual", "rm", "-sf", "lan"); archive_state(False)
ok("LAN lost during a session: the inbox still works", m.select("INBOX")[0] == "OK" and m.fetch("1", "(BODY.PEEK[])")[0] == "OK")
m = login("alice"); ok("LAN lost: new logins list all folders", listing(m)[0] == "OK"); m.logout()

section("Nothing readable on disk")
ex(f"echo control{MARK} > /var/mail/control"); compose("exec", "-T", "roundcube", "bash", "-c", f"echo control{MARK} > /var/roundcube/db/control")
pats = [SUBJ, BODY, f"web{MARK}", PW["alice"], PW["bob"], PW["archive-queue"], f"control{MARK}"]
hits = subprocess.run(["docker", "compose", "exec", "-T", "mailserver", "bash", "-c",
    "cat > /dev/shm/p; grep -raoFf /dev/shm/p / --exclude-dir=proc --exclude-dir=sys --exclude-dir=dev 2>/dev/null; rm /dev/shm/p"],
    input="\n".join(pats), capture_output=True, text=True).stdout
ok("no subject, text or password in the mail server's files", hits.split("\n") == [f"/var/mail/control:control{MARK}", ""], hits[:600])
hits = subprocess.run(["docker", "compose", "exec", "-T", "roundcube", "bash", "-c",
    "cat > /dev/shm/p; grep -raoFf /dev/shm/p / --exclude-dir=proc --exclude-dir=sys --exclude-dir=dev --exclude-dir=tmp 2>/dev/null; rm /dev/shm/p"],
    input="\n".join(pats), capture_output=True, text=True).stdout
ok("no subject, text or password in Roundcube's files", hits.split("\n") == [f"/var/roundcube/db/control:control{MARK}", ""], hits[:600])
ok("Rspamd keeps no history", ex("valkey-cli --scan --pattern 'rs_history*'; ls /var/lib/rspamd/*history* 2>/dev/null").strip() == "",
   ex("valkey-cli --scan --pattern 'rs_history*'; ls /var/lib/rspamd/*history* 2>/dev/null"))
sess = compose("exec", "-T", "roundcube", "bash", "-c", "findmnt -no FSTYPE /tmp; ls /tmp | grep -c ^sess_")[1].split()
ok("Roundcube sessions exist only in memory", sess and sess[0] == "tmpfs" and int(sess[1]) > 0, str(sess))

section("Password change")
before = len(boxes("alice")[0]); new = f"new %{{user}} {secrets.token_hex(8)}"
ok("a wrong old password is refused", script("change-password.sh", "alice", "wrong password 123", new)[0] != 0 and try_login("alice"))
p = subprocess.Popen([f"{REPO}/scripts/change-password.sh", f"alice@{DOM}"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
p.stdin.write(f"{PW['alice']}\n{new}\n"); p.stdin.close()
broken = reads = 0
while p.poll() is None:  # whichever password works must also decrypt
    for pw in (PW["alice"], new):
        m = login("alice", pw, check=False)
        if m.state == "AUTH":
            m.select("INBOX")
            try: broken += m.fetch("1", "(BODY.PEEK[])")[0] != "OK"
            except imaplib.IMAP4.error: broken += 1
            reads += 1
            break
    time.sleep(0.2)
ok("change the password", p.returncode == 0, p.stdout.read())
ok("no moment when login works but mail cannot be read", reads > 3 and broken == 0, f"{broken} of {reads}")
old, PW["alice"] = PW["alice"], new
ok("the new password reads the old mail", len(boxes("alice")[0]) == before)
ok("the old password is refused", not try_login("alice", old))
ok("only one private key file remains", ex(f"ls /etc/dovecot/crypt/alice@{DOM}/*.key | wc -l").strip() == "1")

section("Restart")
compose("restart", "mailserver")
for _ in range(60):
    try:
        if try_login("alice"): break
    except OSError: pass
    time.sleep(1)
ok("everything is still readable after a restart", len(boxes("alice")[0]) == before)
for _ in range(20):
    if "RUNNING" in ex("supervisorctl status split-mail-ledger"): break
    time.sleep(1)
for _ in range(30):
    if all(f":{p} " in ex("ss -ltn") for p in (25, 11332)): break
    time.sleep(1)
ex(RSPAMD); time.sleep(3)
receive([f"alice@{DOM}"], "after@t"); settle(); pull(); ledger_wait(n + 5)
ok("the ledger continues after a restart", listed() == mailboxes(), f"{listed()} / {mailboxes()}")

section("Fail2ban")
for jail in ("dovecot", "postfix"): ex(f"fail2ban-client set {jail} delignoreip 10.98.0.1")
for _ in range(8):
    try: try_login("alice", "wrong password")
    except OSError: break
time.sleep(3)
try: try_login("alice"); banned = False
except OSError: banned = True
ok("repeated wrong passwords ban the address", banned, ex("fail2ban-client status dovecot"))

print(f"\n{sum(results)} of {len(results)} checks passed")
sys.exit(not all(results))
