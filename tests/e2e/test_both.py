"""End-to-end checks of both sides together, through the tunnel. Started by both.sh, which also sets the environment."""
import os
from mail import *

LAN = dict(os.environ, COMPOSE_PROJECT_NAME=os.environ["LAN_PROJECT"], COMPOSE_FILE=os.environ["LAN_FILES"])


def lan(*a, stdin=None):
    r = subprocess.run(["docker", "compose", *a], input=stdin, capture_output=True, text=True, env=LAN)
    return r.returncode, r.stdout + r.stderr


def lan_script(name, *args, lines=()):
    return run_script(name, *args, lines=lines, env=LAN)


def users_file():
    return lan("exec", "-T", "dovecot", "cat", "/srv/accounts/users")[1]


def can_connect(where, service, address, port):
    """bash is in every image used here except the puller's"""
    return where("exec", "-T", service, "bash", "-c", f"timeout 2 bash -c '</dev/tcp/{address}/{port}' 2>/dev/null && echo open")[1].strip() == "open"


def archive_opens(user, password=None):
    m = login(user, password)
    r = {b: m._simple_command("SELECT", f'"Archive/{b}"')[0] for b in ("INBOX", "Sent", "Junk")}; m.logout()
    return all(v == "OK" for v in r.values())


def in_archive(user, box, mid, seconds=30):
    for _ in range(seconds):
        m = login(user); m.select(f'"Archive/{box}"', readonly=True); r = m.search(None, "HEADER", "Message-ID", f"<{mid}>"); m.logout()
        if r[0] == "OK" and r[1][0]: return True
        time.sleep(1)
    return False


section("Setup")
for _ in range(20):  # the tunnel needs a moment after both sides know their keys
    r = lan_script("setup-lan.sh", "queue")
    if r[0] == 0: break
    time.sleep(1)
ok("the LAN creates the archive queue on the VPS", r[0] == 0, r[1] + open(f"{DIR}/ssh/log").read()[-600:])
if r[0]: sys.exit("cannot continue")
wait_mail_server()
r = lan_script("setup-lan.sh")
ok("repeating the setup keeps the keys", r[0] == 0 and set(open(f"{DIR}/lan-keys").read().splitlines()) == {l for l in r[1].splitlines() if "public key:" in l}, r[1])
ok("repeating the queue setup is harmless", lan_script("setup-lan.sh", "queue")[0] == 0)
for u in ("alice", "bob"):
    r = lan_script("add-user.sh", f"{u}@{DOM}", lines=[PW[u]]); ok(f"add-user.sh on the LAN creates {u} on both sides", r[0] == 0 and f"{u}@{DOM}:" in users_file(), r[1])
    if r[0]: sys.exit("cannot continue")
archive_state(True)
ok("a new user can open all archive folders", archive_opens("bob"))
before = users_file()
r = lan_script("add-user.sh", f"bob@{DOM}", lines=[PW["alice"]])
ok("adding an existing user with another password changes nothing", r[0] != 0 and users_file() == before and archive_opens("bob"), r[1])
ok("no password in the LAN's account files", not any(p in lan("exec", "-T", "dovecot", "sh", "-c", "cat /srv/accounts/*")[1] for p in PW.values()))

section("Mail through both sides")
SUBJ, BODY = f"SUBJ{MARK}", f"BODY{MARK}"
receive([f"alice@{DOM}"], "in1@t", subject=SUBJ, body=BODY); submit("alice", f"alice@{DOM}", [f"bob@{DOM}"], "out1@t")
ok("received mail appears in Archive/INBOX", in_archive("alice", "INBOX", "in1@t") and in_archive("bob", "INBOX", "out1@t"), lan("logs", "--tail", "15", "puller")[1])
ok("sent mail appears in Archive/Sent", in_archive("alice", "Sent", "out1@t"))
s = ledger_wait(3); ok("the VPS confirms and empties the queue", s["confirmed"] == 3 and not queue(), str(s))
m = login("alice"); m.select('"Archive/INBOX"')
ok("full-text search works", m.search(None, "BODY", BODY)[1][0].split() == [b"1"])
m.logout(); m = login("bob"); m.select('"Archive/INBOX"')
ok("users see only their own archive", m.search(None, "BODY", BODY)[1][0] == b""); m.logout()

section("The archive is read-only")
tree = lambda: subprocess.run(["bash", "-c", f"cd {DIR}/lan/mail/maildir && find . | sort && find . -type f | sort | xargs sha256sum"], capture_output=True, text=True).stdout
before = tree(); m = login("alice"); m._simple_command("SELECT", '"Archive/INBOX"'); m.state = "SELECTED"
done = {}
for c in (("STORE", "1", "+FLAGS", "(\\Deleted)"), ("EXPUNGE",), ("CREATE", '"Archive/New"'), ("RENAME", '"Archive/Sent"', '"Archive/Gone"'), ("DELETE", '"Archive/Junk"')):
    try: done[c[0]] = m._simple_command(*c)[0]
    except imaplib.IMAP4.error as e: done[c[0]] = str(e)
m2 = login("alice")
try: done["APPEND"] = m2.append('"Archive/INBOX"', None, None, build("x@t", "a@b"))[0]
except imaplib.IMAP4.error as e: done["APPEND"] = str(e)
ok("a mail app cannot change anything in the archive", tree() == before and before.count("\n") > 10, str(done))
ok("the message is still there", in_archive("alice", "INBOX", "in1@t", 3))
r = lan("exec", "-T", "dovecot", "bash", "-c", "touch /srv/archive/x")
ok("even root in the archive server cannot write", r[0] != 0 and "Read-only" in r[1], r[1])

section("Who can reach what")
ok("the mail server reaches the archive", can_connect(compose, "mailserver", "10.98.0.5", 143))
ok("the VPS reaches nothing else on the LAN side", not any(can_connect(compose, "gateway", a, p) for a, p in
   (("10.99.0.2", 22), ("10.99.0.2", 993), ("10.97.0.2", 993), ("10.97.0.3", 143), ("10.97.0.1", 22))))
ok("the LAN reaches the queue and SSH on the VPS", all(can_connect(lan, "gateway", "10.99.0.1", p) for p in (993, 22)))
ok("the LAN reaches nothing else through the tunnel", not any(can_connect(lan, "gateway", "10.99.0.1", p) for p in (25, 80, 143, 443, 465)))
ok("the archive server has no way out", not any(can_connect(lan, "dovecot", a, p) for a, p in (("1.1.1.1", 443), ("10.99.0.1", 993), ("10.97.0.2", 22))))
ids = lan("ps", "-q")[1].split()
ports = subprocess.run(["docker", "inspect", "-f", "{{.HostConfig.PortBindings}}", *ids], capture_output=True, text=True).stdout.split()
ok("the LAN side opens no port", len(ids) == 3 and set(ports) == {"map[]"}, str(ports))
ssh = lambda c: lan("exec", "-T", "gateway", "ssh", "-i", "/keys/ssh", "-o", "BatchMode=yes", "-o", "UserKnownHostsFile=/keys/known_hosts", f"{os.environ['VPS_SSH_USER']}@10.99.0.1", c)
r = [ssh(c) for c in ("id", "", f"add x@{DOM}; id", f"delete alice@{DOM}")]
ok("the LAN's SSH key runs nothing but account commands", all(x[0] != 0 and "request refused" in x[1] for x in r), str(r))

section("Password change")
new = f"new %{{user}} {secrets.token_hex(8)}"; before = users_file()
r = lan_script("change-password.sh", f"alice@{DOM}", lines=["wrong password 123", new])
ok("a wrong old password changes nothing on either side", r[0] != 0 and users_file() == before and archive_opens("alice"), r[1])
r = lan_script("change-password.sh", f"alice@{DOM}", lines=[PW["alice"], new])
ok("change-password.sh on the LAN changes both sides", r[0] == 0 and archive_opens("alice", new) and not try_login("alice"), r[1])
older, PW["alice"], new = PW["alice"], new, f"newer {secrets.token_hex(8)}"
r = account("passwd", "alice", PW["alice"], new)  # as if the LAN lost the connection before the answer
ok("(the VPS alone now has a newer password)", r[0] == 0 and not archive_opens("alice", new), r[1])
r = lan_script("change-password.sh", f"alice@{DOM}", lines=[PW["alice"], new])
ok("repeating the command brings both sides together", r[0] == 0 and archive_opens("alice", new), r[1])
PW["alice"] = new
for _ in range(6): lan("exec", "-T", "dovecot", "doveadm", "auth", "test", f"bob@{DOM}", "wrong")
t = time.time(); ok("wrong passwords do not slow down other people's archive", archive_opens("alice") and time.time() - t < 3, f"{time.time() - t:.1f}s")

section("LAN offline")
before = users_file()
lan("stop", "-t", "3", "gateway"); archive_state(False)
m = login("alice"); ok("the inbox works and all folders are listed", m.select("INBOX")[0] == "OK" and listing(m)[0] == "OK"); m.logout()
receive([f"alice@{DOM}"], "offline@t"); settle()
r = lan_script("change-password.sh", f"alice@{DOM}", lines=[PW["alice"], "another password 1"])
ok("a password change without the VPS changes nothing", r[0] != 0 and users_file() == before and try_login("alice"), r[1])
ok("mail waits in the queue", len(queue()) == 1, str(queue()))
lan("start", "gateway"); archive_state(True)
ok("after the outage the mail is archived and the archive is back", in_archive("alice", "INBOX", "offline@t", 60), lan("logs", "--tail", "15", "puller")[1])
compose("restart", "-t", "3", "gateway"); time.sleep(3)
receive([f"alice@{DOM}"], "again@t"); archive_state(True)
ok("the tunnel recovers after the VPS end restarts", in_archive("alice", "INBOX", "again@t", 60), lan("logs", "--tail", "15", "gateway")[1])
finish()
