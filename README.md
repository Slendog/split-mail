# split-mail

Self-hosted email in two parts, for one person or family.

- `public/` (VPS): receives and sends mail, and holds it encrypted until it is archived.
- `private/` (LAN, no inbound ports from the internet): pulls mail, archives it permanently, confirms.

Status: both sides are built and tested together locally. The design notes are in `docs/spike.md`.
Still to come: expiry, backup and alerts. **Not ready for real mail.**

## Setup

The two sides connect through WireGuard. The LAN dials out, so it needs no open port. Both hosts need the kernel module:
`modprobe wireguard`, and a line `wireguard` in `/etc/modules-load.d/wireguard.conf` to load it at every start.

1. **VPS:** copy `public/.env.example` to `public/.env` and fill it in. Run `docker compose up -d` in `public/`.
   `docker compose logs gateway` prints the VPS's WireGuard key.
2. **LAN:** copy `private/.env.example` to `private/.env` and fill it in, with that key. Run `scripts/setup-lan.sh`.
   It prints the LAN's WireGuard key and SSH key.
3. **VPS:** put the WireGuard key in `public/.env` and run `docker compose up -d` again. Create the user `split-mail`, who must
   be allowed to use Docker, and put this one line in its `~/.ssh/authorized_keys`:
   `restrict,command="/path/to/split-mail/scripts/vps-account.sh" <the LAN's SSH key>`
4. **LAN:** run `scripts/setup-lan.sh queue`, then `scripts/add-user.sh alice@example.com` for each user.
   Without an account the mail server restarts every two minutes; that stops with the first one.
5. **VPS:** make the DKIM key: `docker compose exec mailserver setup config dkim domain example.com`.

Open on the VPS firewall: TCP 25, 80, 443, 465, 993 and UDP 51820. The LAN's account commands reach the VPS's SSH server
from the Docker network 10.98.0.0/24, so allow port 22 from there.

## Passwords

The LAN is the master. Run `scripts/add-user.sh` and `scripts/change-password.sh` there; they change the VPS too. The VPS
cannot change who may open the archive. If the connection breaks halfway, run the same command again.

**A forgotten password cannot be reset without losing that user's mail on the VPS.** The archive is not affected.

Aliases go in `<DATA_PATH>/config/postfix-virtual.cf` on the VPS, one `alias@example.com alice@example.com` per line.
Do not edit the lines there that mention `archive-queue`: they make the archive copies.

## Tests

- `python3 -m unittest discover -s private/puller/tests`
- `python3 -m unittest discover -s public/tests`
- `tests/e2e/public.sh <empty work dir>`: the public side in Docker, about three minutes, no published ports.
- `tests/e2e/both.sh <empty work dir>`: both sides together, about two minutes. It uses real WireGuard if the module is
  loaded, otherwise a plain network in its place. It starts a temporary SSH server that only the test network can reach.

Run the two end-to-end tests one after the other; they use the same addresses.
