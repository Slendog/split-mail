# split-mail

Self-hosted email in two parts, for one person or family.

- `public/` (VPS): receives and sends mail, and holds it encrypted until it is archived.
- `private/` (LAN, no inbound ports from the internet): pulls mail, archives it permanently, confirms.

Status: the design is proven locally (`docs/spike.md`); the public side and the puller are built and tested locally.
Still to come: the private Dovecot and WireGuard, expiry, backup and alerts. **Not ready for real mail.**

## Public side

1. Copy `public/.env.example` to `public/.env` and fill it in. Run `docker compose up -d` in `public/`.
2. Right away, create the queue account: `scripts/add-user.sh archive-queue@example.com`. The mail server waits two
   minutes for a first account, then restarts and waits again.
3. Create users: `scripts/add-user.sh alice@example.com`. Change a password with `scripts/change-password.sh`.
4. Make the DKIM key: `docker compose exec mailserver setup config dkim domain example.com`.

Aliases go in `<DATA_PATH>/config/postfix-virtual.cf`, one `alias@example.com alice@example.com` per line.
Do not edit the lines there that mention `archive-queue`: they make the archive copies.

**A forgotten password cannot be reset without losing that user's mail on the VPS.** The archive is not affected.

## Puller

Copy `private/.env.example` to `private/.env`, put the queue password in `private/secrets/queue_password`,
then run `docker compose up -d` in `private/`.

## Tests

- `python3 -m unittest discover -s private/puller/tests`
- `python3 -m unittest discover -s public/tests`
- `tests/e2e/public.sh <empty work dir>`: the public side in Docker, about three minutes, no published ports.
