# Spike results (27 Dec 2026)

Tested locally in Docker with docker-mailserver 18.1.2 (Dovecot 2.4.1, Postfix 3.10) and Roundcube 1.7.7.
Final run from a clean state: 25 of 25 checks passed, with one limit that was solved later (LAN offline, below).

Rerun: `spike/up.sh <run-dir>`, then `python3 spike/check.py <run-dir>`. Takes about a minute. No ports are published.
Test passwords are random and stay in `spike/test-passwords.local`, which git ignores.
Clean up: `docker rm -f splitmail-spike-{vps,lan,rc}; docker network rm splitmail-spike`.

## Results

| Check | Result | What it needs |
|---|---|---|
| Delivery with only the public key; login unlocks | Pass | Per-user global keys. The private key is wrapped with SHA-256 of the login password |
| `Archive/` with the user's own password | Pass | `imapc` namespace, enabled only at login |
| INBOX usable with the LAN down | Pass, limit solved later | 2 s connection timeout; see below |
| No leaks through index or cache files | Pass after a change | Default settings **do** leak subjects, senders and body previews. Indexes must be in memory |
| Per-user keys with DMS account files | Pass | Password change works without a restart; survives a restart |
| Exactly one archive copy per person | Pass after a change | `recipient_bcc_maps` misses aliases. A self-alias in `postfix-virtual.cf` works |
| Expiry matching (received mail) | Pass | The VPS cannot read headers without the password, so matching uses the mail log: queue ID to LMTP session to UID |

## Changes to the design

1. **Archive copies:** use `alice@… alice@…,archive-queue+alice=…` in `postfix-virtual.cf` instead of `recipient_bcc_maps`.
   Set `enable_original_recipient = no` (otherwise naming a person and their alias delivers twice) and
   `lmtp_destination_recipient_limit = 1` (otherwise the queue copy does not say whose mail it is).
2. **Read-only archive:** Dovecot's ACLs still allowed creating folders. The archive is now mounted read-only into the
   LAN Dovecot, and the puller writes Maildir files directly. This replaces "import into the private Dovecot" in puller step 4.
   Dovecot runs as its own user and shares only the archive's group (`ARCHIVE_GID`), because the files are group-readable.
3. **Confirmation:** the puller marks a queue item `$Archived` instead of deleting it. The VPS cannot decrypt the queue
   but can read this mark. It records the item in the expiry ledger first, then removes it.
4. **Expiry ledger:** a small VPS job must record queue ID and UID from the mail log as mail arrives. A lost log line
   means the message is kept and reported, never deleted.
5. **Subscriptions:** each user must be subscribed to `Archive/INBOX`.

Found while building the public side:

6. **Archive placeholder:** the archive namespace must also exist during delivery, as an empty local folder. Otherwise
   Dovecot silently unsubscribes users from `Archive/`.
7. **Archive queue:** outsiders and users are refused if they write to `archive-queue` directly, so nobody can forge archive mail.
8. **Webmail sessions** stay in memory. Roundcube would otherwise store login passwords on disk together with their key.
9. **Sent mail** is copied by login name, not sender address, so mail sent from an alias is archived too.

## LAN offline: solved while building the public side

The spike left one limit: with the LAN offline, the IMAP `LIST` command failed. A test with Thunderbird 153 ESR showed that
this matters. Started during an outage, it showed errors and did not show new inbox mail.

`public/bin/archive_state.py` now checks the LAN every 5 s. While it is unreachable, new logins get a local stand-in: the
archive folders are listed, but refuse to open. They must not look empty, or a mail app would drop its own message list.
This replaces the `LSUB` workarounds above (`imap_force_lsub`, hidden `LIST-EXTENDED`).

Thunderbird afterwards, tested without a screen through its automation port:

- Already running when the LAN goes away: no errors, new inbox mail arrives.
- Started while the LAN is offline: inbox works, the archive list stays visible, one notice per archive folder.
- LAN back: the archive works again without a restart.
- New account set up while the LAN is offline: all folders are found.

For about 10 s after the LAN disappears, a new login can still get the old error. Phone apps are not tested.

## Smaller notes

- Sender and recipient addresses still appear in the Postfix log on the VPS. Keep log retention short.
- A stolen disk allows offline guessing of passwords, so users need long ones.
- The LAN Dovecot logs a harmless "Read-only file system" error when it opens the archive. Alerts must ignore it.
- A client that marks archive mail as deleted gets `OK`, but nothing changes on the LAN.

## Not tested

Rspamd, Junk and sent-mail matching were open here and are now covered by `tests/e2e/public.sh`.

- Phone apps.
- A real WireGuard tunnel. The outage was simulated by freezing and disconnecting the LAN container.
