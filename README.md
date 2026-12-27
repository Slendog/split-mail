# split-mail

Self-hosted email in two parts, for one person or family.

- `public/` (VPS): receives and sends mail, and holds it encrypted until it is archived.
- `private/` (LAN, no inbound ports from the internet): pulls mail, archives it permanently, confirms.

Status: the design is proven locally (`docs/spike.md`) and the puller is built. The rest is not built yet.

## Puller

Tests: `python3 -m unittest discover -s private/puller/tests`

Setup: copy `private/.env.example` to `private/.env`, put the queue password in `private/secrets/queue_password`,
then run `docker compose up -d` in `private/`.
