# Runbook: Reverse Proxy and TLS

Derived from the reverse-proxy and SSL sections of `README.md`. The nginx
edge terminates TLS and routes every service vhost over the shared
`proxy_network`; certbot is a one-shot helper with a Compose profile and
certificate renewal runs as a host systemd timer (no Docker socket in any
container).

## Prerequisites

- Host bootstrap completed: Docker + Compose plugin, `proxy_network`,
  the external port matrix (80/443), DOCKER-USER firewall and the Loki
  logging-driver plugin installed (`docs/runbooks/bootstrap-host.md`).
- DNS records for every service hostname point at the server IP.
- `proxy/.env` created from `proxy/env.example`; set `NGINX_DATA_DIR` to an
  **absolute** host path (the renewal systemd unit has no `HOME`, so
  `~/...` is rejected) and keep the domain/secrets in gitignored `.env` only.
- A Let's Encrypt account e-mail address and an editable checkout of this
  repository.
- Compose wrapper available from the repo root: `./scripts/compose.sh proxy ...`.
- Certificate files will live under `/etc/letsencrypt/live/<hostname>/` inside
  the nginx container (bind-mounted from `${NGINX_DATA_DIR}/certbot-etc`).

## Steps

1. **Create the proxy directory tree and copy the base configuration:**

   ```bash
   mkdir -p "${NGINX_DATA_DIR}/config/services-config"
   mkdir -p "${NGINX_DATA_DIR}/certbot-challenges"
   mkdir -p "${NGINX_DATA_DIR}/certbot-etc"
   mkdir -p "${NGINX_DATA_DIR}/certbot-logs"
   cp ./proxy/nginx.conf "${NGINX_DATA_DIR}/config/"
   cp ./proxy/ssl-params.conf "${NGINX_DATA_DIR}/config/"
   cp ./proxy/security-headers.conf "${NGINX_DATA_DIR}/config/"
   ```

   Keep `${NGINX_DATA_DIR}/certbot-etc` root-only (`chmod -R go-rwx`); it
   contains the ACME account and private keys. Avoid broad recursive chmods on
   application data.

2. **Prepare the per-service vhost files** under
   `${NGINX_DATA_DIR}/config/services-config/` from the repo templates
   (`proxy/jitsi.conf`, `proxy/wordpress.conf`, `proxy/nextcloud.conf`,
   `proxy/collabora.conf`, `proxy/grafana.conf`, `proxy/status.conf`). For
   each enabled service:

   - replace every placeholder hostname in both port-80 and port-443 server
     blocks with the real hostname;
   - keep the dedicated `location /.well-known/acme-challenge/` block before
     any HTTP→HTTPS redirect so certificate issuance/renewal can use the
     webroot `/var/www/certbot-challenges/`;
   - point `ssl_certificate` / `ssl_certificate_key` at
     `/etc/letsencrypt/live/<hostname>/fullchain.pem` and `privkey.pem`;
   - keep the HTTP→HTTPS redirect inside `location /`, never at server level
     (a server-level `return 301` would swallow the ACME challenge);
   - only enable the `include /etc/nginx/services-config/<vhost>.conf;` line
     in `${NGINX_DATA_DIR}/config/nginx.conf` **after** the matching
     certificate exists, otherwise nginx fails its config test/reload.

3. **Issue the first certificate for a hostname** with the one-shot certbot
   service. Keep HTTPS disabled/commented in the vhost until this succeeds:

   ```bash
   ./scripts/compose.sh proxy --profile certbot run --rm certbot certonly \
     --webroot -w /var/www/certbot-challenges \
     -d <hostname> \
     --email <your-email@example.com> \
     --agree-tos --no-eff-email
   ```

   `certbot` is profile-guarded (`profiles: ["certbot"]`); plain
   `./scripts/compose.sh proxy up -d` skips it. Never run it without explicit
   arguments. If an old failed one-shot container exists, remove it once with
   `docker rm certbot_le`.

4. **Enable the vhost include (now that its certificate exists), test and
   start/reload the proxy:**

   ```bash
   ./scripts/compose.sh proxy config --quiet
   ./scripts/compose.sh proxy up -d
   ./scripts/compose.sh proxy exec nginx nginx -t
   ./scripts/compose.sh proxy exec nginx nginx -s reload
   ```

   The edge now serves HTTPS for the enabled vhosts; the status/health
   endpoints (`proxy/status.conf`) remain allow-listed to loopback/Docker
   ranges only and must not be publicly exposed.

5. **Install the host-side certificate renewal timer** (replace the
   `ExecStart` checkout path in `proxy/systemd/certbot-renew.service` first,
   and ensure `NGINX_DATA_DIR` in `proxy/.env` is absolute):

   ```bash
   sudo cp proxy/systemd/certbot-renew.service proxy/systemd/certbot-renew.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now certbot-renew.timer
   ```

   `proxy/scripts/renew-certificates.sh` renews through the same profile-
   guarded one-shot certbot service, restricts `certbot-etc` to root,
   validates `nginx -t` then reloads gracefully, and checks every certificate
   against `CERTBOT_EXPIRY_WARN_DAYS` (default 21). If the old `certbot_renew`
   sidecar exists from an earlier deployment, remove it explicitly:
   `docker rm -f certbot_renew` (or `./scripts/compose.sh proxy up -d
   --remove-orphans`).

## Verification

- `./scripts/compose.sh proxy ps` shows `nginx_reverse_proxy` Up/healthy.
- `./scripts/compose.sh proxy exec nginx nginx -t` reports successful syntax
  and test; `curl -fsSI https://<hostname>/` returns the expected HTTPS
  response/redirect and a valid certificate chain.
- `curl -fsS -H 'Host: localhost' http://127.0.0.1/health` returns the
  internal stub_status body (only from loopback/Docker ranges).
- `./scripts/compose.sh proxy --profile certbot run --rm certbot certificates`
  lists the issued certificates; `systemctl list-timers
  certbot-renew.timer` shows the next run.
- Manual renewal check: `sudo systemctl start certbot-renew.service` then
  `systemctl status certbot-renew.service` (no `ERROR:` lines) and
  `sudo certbot` fail-safe checks via `journalctl -u certbot-renew.service`.

## Rollback

- Before editing `nginx.conf` or a vhost, copy the live files into a
  timestamped backup directory with restrictive permissions (e.g.
  `${NGINX_DATA_DIR}/config-backups/<timestamp>/`); keep the previous
  `certbot-etc` untouched.
- **Broken config/reload**: restore the backed-up `nginx.conf` and vhost
  files, run `./scripts/compose.sh proxy exec nginx nginx -t`, then
  `./scripts/compose.sh proxy exec nginx nginx -s reload`. If nginx is not
  running, restore the files and start it with `./scripts/compose.sh proxy up
  -d`.
- **Missing/invalid certificate**: comment out the new vhost include (and its
  HTTPS server block) and re-test/reload; never leave an active include that
  references a missing certificate.
- **Renewal timer regression**: `sudo systemctl disable --now
  certbot-renew.timer`; restore the previous unit/timer files or the previous
  renewal mechanism, then `sudo systemctl daemon-reload`. Keep the existing
  certificates in `certbot-etc` (do not delete them).
