"""Helpers shared by the end-to-end tests. The shell scripts set the environment."""
import hashlib, http.cookiejar, imaplib, json, os, re, secrets, smtplib, ssl, subprocess, sys, time, urllib.parse, urllib.request

REPO, DIR = sys.argv[1:3]
DOM, HOST, VPS = "example.test", "mail.example.test", "10.98.0.2"
PW = {u: f"{u} %{{user}} {secrets.token_hex(8)}" for u in ("alice", "bob", "archive-queue")}
CTX = ssl.create_default_context(cafile=f"{DIR}/ca.pem")
MARK = secrets.token_hex(4)
results = []
START = time.time()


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


def run_script(name, *args, lines=(), env=None):
    r = subprocess.run([f"{REPO}/scripts/{name}", *args], input="".join(l + "\n" for l in lines), capture_output=True, text=True, env=env)
    return r.returncode, r.stdout + r.stderr


def account(action, user, *lines):
    """What the LAN's SSH key may run on the VPS."""
    return run_script("vps-account.sh", action, f"{user}@{DOM}", lines=lines)


class TLS(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        import socket
        return self.context.wrap_socket(socket.create_connection((VPS, port), timeout), server_hostname=HOST)


class IMAP(imaplib.IMAP4_SSL):
    def _create_socket(self, timeout):
        import socket
        return self.ssl_context.wrap_socket(socket.create_connection((VPS, 993), 30), server_hostname=HOST)


def login(user, password=None, check=True, retry=True):
    m = IMAP(HOST, 993, ssl_context=CTX)
    try:
        good = m._simple_command("LOGIN", f"{user}@{DOM}", m._quote(password or PW[user]))[0] == "OK"
    except imaplib.IMAP4.abort:  # Dovecot reloads after an account change; mail apps reconnect, and so do we
        if not retry: raise
        print("note  connection dropped during login:", ex("tail -400 /var/log/mail/mail.log | grep -iE 'reload|master:|kick|SIGHUP|shutting' | tail -4"), flush=True)
        time.sleep(2)
        return login(user, password, check, retry=False)
    if good:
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


def archive_state(online):
    for _ in range(40):
        if ("imapc" in ex("cat /run/split-mail/archive-state")) == online: return time.sleep(2)
        time.sleep(1)


def listing(m):
    m.untagged_responses = {}
    return m._simple_command("LIST", '""', '"*"')[0], b" ".join(m.untagged_responses.get("LIST", [])).decode()


def wait_mail_server():
    for _ in range(60):
        if all(f":{p} " in ex("ss -ltn") for p in (25, 465, 993, 11332)): break
        time.sleep(1)
    for jail in ("dovecot", "postfix"): ex(f"fail2ban-client set {jail} addignoreip 10.98.0.1")
    ex(RSPAMD)


def finish():
    print(f"\n{sum(results)} of {len(results)} checks passed")
    sys.exit(not all(results))
