# Update Runbook

Operational notes for certificate renewal, pre-update database backups,
MariaDB series changes and monitoring in this repository.

## Pre-Update Database Backups

`backup/backup-databases.timer` runs `backup/backup-databases.sh` hourly at
HH:05:00, 8m10s before the Watchtower window (HH:13:10). It calls the verified
`nextcloud/backup_db.sh` and `wordpress/backup_db.sh` scripts, gzips the dumps,
verifies each with `gzip -t` plus `CREATE TABLE` schema and dump-footer checks,
publishes only verified `.sql.gz` files into `db_backup/` (or `BACKUP_DIR`),
applies 48h retention and uses `flock` to reject overlapping runs.

Failure semantics: dump/verification errors are logged as `ERROR:` lines and
fail the systemd unit (`systemctl --failed`, `journalctl -u
backup-databases.service`); an optional sendmail alert goes to `root`. The
previous verified dump stays the newest; Watchtower is not hooked or modified.
Recovery steps per stack (previous image/MariaDB pin in `.env`, restore into
the pinned series) are documented in the README section "Database Backups and
Recovery".

## After a MariaDB major-series change

When a stack's `MARIADB_VERSION` major series changes (for example `11.7` to
`13.1`), the new server binary starts against `mysql` system tables that keep
the previous series' schema until `mariadb-upgrade` has run. The server works,
but tooling that reads system tables fails - live incident (2026-12-20): the
hourly backup's `mariadb-dump` aborted with

    mariadb-dump: Couldn't execute 'SHOW PACKAGE STATUS WHERE Db = 'wordpress'':
    Column count of mysql.proc is wrong. Expected 22, found 21.
    Created with MariaDB 110702, now running 130102.
    Please use mariadb-upgrade to fix this error (1558)

because `SHOW PACKAGE STATUS` (part of the `--routines` dump) reads
`mysql.proc`. The WordPress dump of the run failed while the Nextcloud dump
(series unchanged) verified normally.

Run once while the bumped series is up - same protected-credentials pattern
as the backup and restore scripts (credentials never appear in argv):

```bash
docker exec -i wordpress_db sh <<'EOF'
umask 077
set -C
case "$MYSQL_ROOT_PASSWORD" in *\"*|*\\*)
  echo "ERROR: ROOT_PASSWORD must not contain a double quote or backslash" >&2
  exit 78
esac
printf '[client]\nuser=root\npassword="%s"\n' "$MYSQL_ROOT_PASSWORD" > /var/tmp/upgrade.cnf
mariadb-upgrade --defaults-extra-file=/var/tmp/upgrade.cnf
rc=$?
rm -f /var/tmp/upgrade.cnf
exit $rc
EOF
```

(`wordpress_db` here - substitute the stack's DB container, e.g. `nextcloud_db`.)

Notes:

- MariaDB supports in-place upgrades one major series at a time - do not skip
  a series when bumping the pin (major-upgrade policy discussion: #79).
- The official `mariadb` image can run `mariadb-upgrade` automatically on
  container start when `MARIADB_AUTO_UPGRADE=1` is set (opt-in; it also keeps
  a backup of the system database unless `MARIADB_DISABLE_UPGRADE_BACKUP=1`).
- After the upgrade the next backup run produces a verified dump again;
  verify with `sudo systemctl start backup-databases.service`.

## Certificate Renewal

Certificate renewal runs on the host via the `certbot-renew.timer` systemd
timer. It fires daily at 03:00 with `RandomizedDelaySec=30m` and
`Persistent=true`, so missed runs execute after boot.

The timer starts `proxy/scripts/renew-certificates.sh` as a one-shot service:

1. Renew certificates with `certbot renew` through the one-shot compose
   service (`docker compose --profile certbot -f docker-compose.proxy.yml
   run --rm certbot renew --webroot ...`; the `certbot` profile keeps plain
   `up -d` from starting the helper without arguments).
2. Restrict certificate data with `chmod -R go-rwx` on `certbot-etc`.
3. Test the nginx configuration with `nginx -t`, then reload gracefully with
   `nginx -s reload`.
4. Check that every certificate is valid for at least
   `CERTBOT_EXPIRY_WARN_DAYS` days (default `21`).

Failure semantics: `Requisite=docker.service` means that if Docker was
deliberately stopped, the unit fails loudly instead of starting the Docker
daemon and its `restart:` containers. Alerts are available via
`journalctl -u certbot-renew.service` and failed units via
`systemctl --failed`. An optional mail alert is sent to `root` only when
`sendmail` is installed.

Manual run:

```bash
sudo systemctl start certbot-renew.service
```

## Watchtower Update Watchdog

Watchtower is deliberately left self-updating (no
`com.centurylinklabs.watchtower.enable=false` label): the updater receives the
same hourly HH:13:10 security-fix window as the other containers. The
socket-proxy remains manual because stopping it would break Watchtower's own
API connection. Trade-off: a broken self-update would stop all updates and
Watchtower's own failure notifications, so liveness is watched externally.

Grafana provisioned rules in
`monitoring/grafana/provisioning/alerting/watchtower-watchdog.yml` alert via
the `email-alerts` contact point (Grafana SMTP, independent of Watchtower):

- `watchtower-no-successful-run` (Loki): no `Update session completed`
  (`nickfedor/watchtower`) or `Session done` (legacy v1) line from
  `{service="watchtower"}` within 2h (hourly window plus tolerance).
- `watchtower-container-missing` (Prometheus/cAdvisor):
  `container_last_seen{name="watchtower"}` older than 90 minutes (secondary
  signal; `noDataState: OK`).

If the cAdvisor container-name label is unavailable in this deployment (see
*Monitoring* below), the Prometheus series is absent and that rule stays
silent; the independent Loki completion-log rule remains the primary
successful-run detector. Deploy/prerequisites are covered in the README
*Watchtower Setup -> Liveness watchdog* section.

## Monitoring

cAdvisor mounts the host root read-only, but `/rootfs/run` is masked with a
tmpfs. This removes Docker API access (see
`tests/test_docker_daemon_access.py`). Trade-off: cAdvisor exposes only raw
cgroup metrics, and Docker container names/labels are no longer present in
cAdvisor metrics. The Docker socket is equivalent to host root, so this is
intentional.

### Centralized logging and detection (issue #82)

Container logs now persist independently of the container lifecycle (json-file
logs disappear on every Watchtower recreate). The path is:

1. Each stack compose uses the Docker `loki` logging driver
   (`loki-url: http://localhost:3100/loki/api/v1/push`, labels
   `container_name={{.Name}},service=<stack>`, tenant `<stack>`).
2. Loki is published on `127.0.0.1:3100` only (documented as a `loopback`
   entry in `docs/port-matrix.yml`). The driver runs in the host dockerd
   context, so container DNS names are not resolvable - keep the URL on
   `localhost`.
3. Loki retains logs for 30 days (`retention_period: 720h`) via the compactor
   with a persistent `/loki/compactor` volume.
4. Grafana loads provisioned datasources and alert rules from
   `monitoring/grafana/provisioning/` copied into
   `${MONITORING_DATA_DIR}/grafana/provisioning/`. Alert e-mail delivery is
   configured with `GF_SMTP_*` and `ALERT_EMAIL_TO` in `monitoring/.env`
   (placeholders in `monitoring/env.example`, real credentials only in the
   gitignored `.env`).

Prerequisite and rollout order: start the monitoring stack first, install the
host plugin `docker plugin install grafana/loki-docker-driver:latest --alias
loki --grant-all-permissions`, verify `docker plugin ls` shows it ENABLED and
ACTIVE, and only then recreate the other stacks. Without the plugin every
`up` fails with `logger: no log driver named 'loki'`. See README
"Required Docker Plugins", "Monitoring -> Centralized container logging" and
"Detection and alerting" for the full setup and live verification steps.

Provisioned alerts (Grafana unified alerting -> e-mail contact point
`email-alerts`):

- **fail2ban ban spike**: >5 `Ban` lines per hour from the fail2ban logs in
  Loki (`service=~"monitoring|nextcloud"`).
- **Container restart or disappearance outside the Watchtower window**:
  cAdvisor `container_start_time_seconds` / `container_last_seen` in
  Prometheus; the HH:13:10 Watchtower window is excluded by a
  minute-of-hour guard (minutes :13-:18 suppressed, covering the 300s
  post-recreate window). It is timezone- and DST-independent; widen the
  upper bound if Watchtower sessions drift later than :18.

Verify delivery with a Grafana contact-point test notification and a safe
trigger (restart a non-critical container outside the window / test fail2ban
ban of a documentation IP). Host journald-based rules (sshd auth failures,
failed systemd units) are a documented follow-up because no monitoring
container has journald access.
