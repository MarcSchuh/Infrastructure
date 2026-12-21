# AGENTS.md — Infrastructure Agent Entrypoint

This repository is the reproducible, Docker-Compose-based infrastructure for a
small self-hosted server (reverse proxy/TLS via nginx + certbot, Jitsi,
WordPress, Nextcloud with Collabora, monitoring/logging/alerting, fail2ban,
Watchtower, jumphost, BOINC). It is infrastructure as code for agents and
humans: every deployed configuration lives here, host-local state is limited
to gitignored `.env` files and `*.local.yml` overlays, and every change is
validated by the guard-test suite before it is rolled out.

## Working model

1. Read the matching runbook in `docs/runbooks/<topic>.md` before changing or
   deploying a service. Start with `docs/runbooks/bootstrap-host.md`, then
   `docs/runbooks/reverse-proxy.md`, then the service runbooks in this order:
   **bootstrap → proxy → services**. Phase 1 ships the bootstrap-host and
   reverse-proxy runbooks; remaining service runbooks follow in Phase 2.
2. Use `scripts/compose.sh <stack> ...` from the repository root for every
   compose operation (it owns each stack's `-f` file set and fails safe for
   the required Nextcloud overlay). Never invent a raw `docker compose -f ...`
   invocation.
3. Keep changes small, focused and covered by a guard test. Do not edit
   `.github/workflows/*` or commit host-local state/secrets.

## Validation gates (`tests/`)

`tests/` is the merge gate. Run both checks before proposing/opening a PR:

```bash
python3 -m pytest tests/ -q
yamllint .
```

Current local baseline: **157 passed, 9 skipped** (Layer C Docker-daemon
tests skip locally without a daemon; CI sets `INFRASTRUCTURE_TESTS_REQUIRE_DOCKER=1`
and fails closed, so CI must be 6/6 green). `yamllint .` must exit 0. New
behaviour needs a focused Layer A guard test (optionally Layer B/C when it
validates compose/nginx/promtool/loki structure).

## Rollout pattern

Every change follows **backup → deploy → verify → auto-rollback**:

1. **Backup** any live files/database before touching them (keep backups
   outside Git, with restrictive permissions).
2. **Deploy** through the documented wrapper, e.g.
   `./scripts/compose.sh <stack> up -d`; enable new vhosts only after the
   certificate exists and run `nginx -t` before reload/restart.
3. **Verify** health checks, container state and targeted logs/alerts; record
   the measured result.
4. **Rollback automatically or immediately** on any failed check (restore the
   backup, re-test, reload the previous config; never leave a broken edge
   config active).

## Secrets

Secrets live **only** in the gitignored `.env` files (and `*.local.yml`
overlays where applicable). Never commit `.env` files, real credentials,
tokens or personal domains/IPs. Use placeholders like `<your-domain>`,
`example.com` and `<ip_address>`. `docker inspect` output must never include
`Config.Env` in diffs, comments or logs.

## Human tasks first

The deliberate non-agent steps must be completed by a human before an agent
rolls out a fresh host:

- **Domain**: own/choose the public domain and registrable names.
- **DNS records**: point the required hostnames (and wildcard if needed) at
  the server IP.
- **Server**: provision the Ubuntu host and provide SSH access.
- **Secrets**: generate and place the real per-stack secrets in the
  gitignored `*.env` files (`env.example` templates only contain placeholders).
- **TLS/ACME account**: provide the e-mail address for Let's Encrypt account
  registration (and any DNS/registrar access needed for records).

## References

- `docs/runbooks/` — operational runbooks (Phase 1:
  `bootstrap-host.md`, `reverse-proxy.md`; service runbooks follow).
- `docs/port-matrix.yml` — authoritative external port, bind and
  enforcement matrix (UFW / DOCKER-USER / loopback).
- `docs/UPDATE_RUNBOOK.md` — pre-update backups, MariaDB major-series changes,
  certificate renewal, Watchtower update policy/watchdog and monitoring.
- `README.md` — current full reference until the Phase 3 frontpage cut-down.
  Known naming rule: use `LOCAL_NEXTCLOUD_DATA_DIR` for the host data path;
  Watchtower remains the self-updater as described in
  `docs/UPDATE_RUNBOOK.md` and the active
  `watchtower/docker-compose.watchtower.yml`.
