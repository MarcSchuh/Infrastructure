# Update Runbook

Operational notes for certificate renewal and monitoring in this repository.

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
