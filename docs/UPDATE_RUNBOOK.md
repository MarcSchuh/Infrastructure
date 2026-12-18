# Update Runbook

This runbook defines the reviewed update process for every stack in this
repository. **No container is updated automatically**: containers only change
when an operator runs the commands below, and every image version is controlled
by the `*_VERSION` variables in the stack's `.env` (copied from `env.example`).
Set them to concrete reviewed releases - never leave `latest`/`stable` in use
once the stack is in production.

Update notifications are handled by reviewed dependency-update pull requests
(GitHub Actions and Python test dependencies via Dependabot in
`.github/dependabot.yml`; container image version bumps arrive as reviewed PRs
once image pinning is automated, see issue #28).

## Standard procedure (every stack)

1. **Choose the target version** from the upstream release notes. Never skip a
   major version for applications that require step-by-step upgrades
   (Nextcloud upgrades one major version at a time). Read breaking changes
   before changing a version pin.
2. **Create a current backup** of the stack (see the stack section below).
   Verify that the backup is restorable before you rely on it.
3. **Pick a maintenance window** and announce it. Stateful stacks may be
   unavailable or read-only during the upgrade.
4. **Pin the target version** in `<stack>/.env` (the `*_VERSION` variables) and
   review the diff.
5. **Pull and recreate explicitly** (from the stack directory):
   ```bash
   docker compose -f docker-compose.<stack>.yml pull
   docker compose -f docker-compose.<stack>.yml up -d
   ```
6. **Run the stack-specific migration** (if any) and **verify** with the checks
   listed below before ending the maintenance window.
7. **On failure** follow the rollback/restore decision below. Do **not**
   silently retry with a newer major version.

## Rollback or restore?

| Situation | Action |
| --- | --- |
| Upgrade failed before any data/schema migration ran | Roll back the image: set the previous `*_VERSION`, `docker compose pull && docker compose up -d`, verify |
| Application/database performed an irreversible schema or data migration | **Restore only**: revert the application version *and* restore the tested pre-upgrade database/data backup. Downgrading MariaDB data directories in place is unsupported |
| Upgrade failed and the application is in maintenance mode | Keep maintenance mode enabled until the upgrade is completed or the backup is restored; never expose a half-migrated instance |
| Restore itself fails | Keep the service offline/maintenance mode, keep logs and the failed backup, and re-run the restore with another verified backup |

## Jitsi

Components: `prosody`, `jicofo`, `jvb`, `web` (all share one coordinated
`JITSI_VERSION` pin - never update them independently).

- **Backup:** `${CONFIG_DIR}` (host path, normally
  `${NGINX_DATA_DIR}/config/services-config`), which contains the Prosody data
  and all component configs.
- **Update:** change `JITSI_VERSION` in `jitsi/.env` to the reviewed release
  (prefer a concrete version over `stable`), then `pull` and `up -d` all four
  components together.
- **Verify:** all four containers are running and the ones with healthchecks
  (`jvb`, `web`) report healthy (`docker compose -f docker-compose.jitsi.yml ps`),
  `https://<jitsi-domain>` loads through the reverse proxy, create and join a
  meeting with audio/video from two clients (JVB media path), and existing
  users can still authenticate.
- **Rollback/restore:** roll back `JITSI_VERSION` to the previous pin and
  recreate all four components together. If the config/data format changed,
  restore `${CONFIG_DIR}` from the backup while the stack is stopped.

## WordPress

Components: `wordpress` and `wordpress_db` (MariaDB) form a coordinated pair.

- **Backup:** verified logical database dump and the WordPress files under
  `${DATA_DIR}/html`:
  ```bash
  docker exec wordpress_db sh -c 'exec mariadb-dump --single-transaction --quick --routines --triggers --events "$MYSQL_DATABASE"' > wordpress_pre_upgrade.sql
  tail -n 1 wordpress_pre_upgrade.sql   # must show "-- Dump completed on ..."
  ```
- **Update:** WordPress applies its own minor/security core updates inside the
  current release line (application behaviour); major core releases as well as
  plugin and theme updates are reviewed and run manually in wp-admin. For
  container updates pin `WORDPRESS_VERSION` and `MARIADB_VERSION` in
  `wordpress/.env`, then `pull` and `up -d`.
- **Verify:** `https://<wordpress-domain>` and `/wp-admin` load, log in as
  admin, check a post and the plugin list, confirm `wordpress_db` is healthy and
  the tables exist.
- **Rollback/restore:** rolling back the `WORDPRESS_VERSION` image is safe while
  no database migration ran. **MariaDB major upgrades are one-way**: after a
  major `MARIADB_VERSION` change the only valid recovery is restoring the
  pre-upgrade dump into the previous major version.

## Nextcloud

Components: `nextcloud_app`, `nextcloud_cron`, `nextcloud_db` (MariaDB),
`nextcloud_redis` and `nextcloud_fail2ban` form a coordinated stack.
Nextcloud supports **only one major version step at a time**
(`NEXTCLOUD_VERSION` pin); the cron container image must run the same release
as the app, while MariaDB/Redis use their own reviewed version pins.

- **Backup:** verified logical database dump, `${LOCAL_NEXTCLOUD_DATA_DIR}`
  (config, apps, data) and a record of the currently deployed `*_VERSION` pins:
  ```bash
  docker exec nextcloud_db sh -c 'exec mariadb-dump --single-transaction --quick --routines --triggers --events "$MYSQL_DATABASE"' > nextcloud_pre_upgrade.sql
  tail -n 1 nextcloud_pre_upgrade.sql   # must show "-- Dump completed on ..."
  ```
- **Update:**
  1. With the old version still running, enable maintenance mode:
     `docker exec -u www-data nextcloud_app php occ maintenance:mode --on`
  2. Pin exactly the next supported major version in `nextcloud/.env`
     (`NEXTCLOUD_VERSION`; the cron image follows `NEXTCLOUD_VERSION`), then
     `pull` and `up -d`. The Nextcloud image entrypoint performs the core
     migration (`occ upgrade`) automatically at container start: it refuses to
     start across more than one major version and never downgrades. There is
     no switch to defer the migration - that is why the backup and the
     maintenance window happen first.
  3. Update apps and finish:
     ```bash
     docker exec -u www-data nextcloud_app php occ app:update --all --no-interaction
     docker exec -u www-data nextcloud_app php occ maintenance:mode --off
     ```
     Only disable maintenance mode after a successful upgrade.
- **Verify:** `docker exec -u www-data nextcloud_app php occ status` reports the
  expected version, `php occ integrity:check-core -n` passes, the web UI and
  desktop/mobile sync work, `nextcloud_cron` logs are clean and no update
  notification remains in the admin overview.
- **Rollback/restore:** the schema migration runs during `up -d` (image
  entrypoint), so **after recreating the container image rollback is no longer
  supported**. The only valid recovery is restoring the pre-upgrade state:
  previous version pins, the pre-upgrade files (`${LOCAL_NEXTCLOUD_DATA_DIR}`),
  and the pre-upgrade database - either the backed-up MariaDB data directory
  (`${LOCAL_NEXTCLOUD_DATA_DIR}/db`) or the verified dump imported into a
  fresh previous-major MariaDB instance. If an upgrade fails, keep maintenance
  mode enabled and never jump to a newer major version on top of the failed
  one.

## Proxy (nginx and Certbot)

Components: `nginx`, the one-shot `certbot` service and `certbot-renew`.

- **Backup:** `${NGINX_DATA_DIR}/config` and `${NGINX_DATA_DIR}/certbot-etc`.
- **Update:** pin `NGINX_VERSION` and `CERTBOT_VERSION` in `proxy/.env`, then
  `pull` and `up -d` so nginx and the renewal container are recreated together
  with the new pins; the certbot client runs on demand
  (`docker compose ... run --rm certbot ...`) and the scheduled renewal.
- **Verify:** `docker exec nginx_reverse_proxy nginx -t`, every proxied site
  answers over HTTPS, and `certbot-renew` is running with recent renewal logs.
- **Rollback/restore:** roll back `NGINX_VERSION` and recreate nginx; restore
  `${NGINX_DATA_DIR}/config` if a configuration change broke the proxy.

## Monitoring

Components: `prometheus`, `node_exporter`, `cadvisor`, `grafana`, `loki`,
`promtail`, `nginx_exporter`, `fail2ban`.

- **Backup:** `${MONITORING_DATA_DIR}/grafana`, `grafana_logs`,
  `${MONITORING_DATA_DIR}/prometheus` and `loki` if metric/log history matters,
  plus the deployed config copies under `${MONITORING_DATA_DIR}`
  (`prometheus/config`, `loki/config`, `promtail/config`, `fail2ban/*`) - the
  files under `monitoring/` in the repository are only the pristine templates.
- **Update:** pin the versions controlled by `monitoring/.env` (`*_VERSION`),
  then `pull` and `up -d` (`fail2ban` and `nginx_exporter` image pinning is
  tracked in issue #28). Prometheus and Loki cannot be downgraded after a TSDB
  schema change; treat their data as non-critical and keep a copy before major
  jumps.
- **Verify:** all containers are running and those with healthchecks report
  healthy, Prometheus targets are up and Grafana loads dashboards and data
  sources.
- **Rollback/restore:** roll back image pins and recreate; if a TSDB schema
  change already happened, start with a fresh data directory and restore the
  Grafana backup instead of downgrading.

## Jumphost

Components: `jumphost` (`linuxserver/openssh-server`).

- **Backup:** `${CONFIG_DIR}` (authorized keys, sshd config, host keys).
- **Update:** pin `SSH_SERVER_VERSION` in `jumphost/.env`, then `pull` and
  `up -d`.
- **Verify:** container healthcheck passes, key-based login on `${SSH_PORT}`
  works, and a reverse tunnel on `${JUMP_PORT}` is reachable.
- **Rollback/restore:** roll back `SSH_SERVER_VERSION` and recreate; restore
  `${CONFIG_DIR}` if keys or sshd config were changed.

## BOINC

Components: `boinc`.

- **Backup:** `${BOINC_DATA_DIR}` (project state and results).
- **Update:** pin `BOINC_VERSION` in `boinc/.env`, then `pull` and `up -d`.
- **Verify:** the container is running (it has no healthcheck), the BOINC GUI
  RPC login works and the client shows the configured projects.
- **Rollback/restore:** roll back `BOINC_VERSION` and recreate; restore
  `${BOINC_DATA_DIR}` if client state was damaged.
