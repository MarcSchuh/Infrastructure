# Update Runbook

Operational notes for certificate renewal, pre-update database backups and
monitoring in this repository.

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

## Certificate Renewal

Certificate renewal runs on the host via the `certbot-renew.timer` systemd
timer. It fires daily at 03:00 with `RandomizedDelaySec=30m` and
`Persistent=true`, so missed runs execute after boot.

The timer starts `proxy/scripts/renew-certificates.sh` as a one-shot service:

1. Renew certificates with `certbot renew` through the one-shot compose
   service.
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

## Monitoring

cAdvisor mounts the host root read-only, but `/rootfs/run` is masked with a
tmpfs. This removes Docker API access (see
`tests/test_docker_daemon_access.py`). Trade-off: cAdvisor exposes only raw
cgroup metrics, and Docker container names/labels are no longer present in
cAdvisor metrics. The Docker socket is equivalent to host root, so this is
intentional.
