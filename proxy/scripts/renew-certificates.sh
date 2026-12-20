#!/bin/sh
# Host-side certificate renewal, run by certbot-renew.timer (see proxy/systemd/
# and README "Certificate Renewal"). No container gets Docker daemon access:
# the one-shot certbot service only mounts its data directories; this script
# uses the docker CLI like a documented manual issuance.
#
# renew (webroot) -> restrict certbot-etc to root -> nginx -t + graceful
# nginx -s reload (no restart, no outage) -> every certificate must be valid
# for CERTBOT_EXPIRY_WARN_DAYS (default 21). Any failure exits non-zero with
# an ERROR line (systemd marks the unit failed); with sendmail installed a
# local alert is mailed to root.
set -eu

alert() {
    echo "ERROR: $*" >&2
    if command -v sendmail >/dev/null 2>&1; then
        printf 'Subject: [certbot-renew] certificate alert on %s\n\n%s\n\nHost: %s\n' \
            "$(hostname)" "$*" "$(hostname)" | sendmail root 2>/dev/null || true
    fi
}

PROXY_DIR="${INFRASTRUCTURE_PROXY_DIR:-$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)}"
if [ -f "$PROXY_DIR/.env" ]; then
    # A systemd service has no login context: HOME is unset there, and
    # sourcing .env would expand home-based assignment values (~, $HOME,
    # ${HOME} - optionally behind `export`) against an EMPTY home, silently
    # turning `~/nginx` into `/nginx` instead of failing. Fail early with an
    # actionable message and require absolute paths.
    HOME_PATH_RE="^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*=[[:space:]]*[\"']?(~|[$]HOME|[$][{]HOME[}])"
    if [ -z "${HOME:-}" ] && grep -Eq "$HOME_PATH_RE" "$PROXY_DIR/.env"; then
        alert "proxy/.env has values based on '~' or \$HOME, but HOME is not set (no login context, e.g. systemd) - use absolute paths for NGINX_DATA_DIR and friends in proxy/.env"
        exit 1
    fi
    set -a
    # shellcheck disable=SC1090
    . "$PROXY_DIR/.env"
    set +a
fi

if [ -z "${NGINX_DATA_DIR:-}" ]; then
    alert "NGINX_DATA_DIR must be set in proxy/.env"
    exit 1
fi
case "$NGINX_DATA_DIR" in
    /*) ;;
    *)
        alert "NGINX_DATA_DIR must be an absolute host path (got '$NGINX_DATA_DIR')"
        exit 1
        ;;
esac
NGINX_CONTAINER="${NGINX_CONTAINER_NAME:-nginx_reverse_proxy}"
CERT_DIR="${NGINX_DATA_DIR}/certbot-etc"
if [ ! -d "$CERT_DIR" ]; then
    alert "certificate directory $CERT_DIR does not exist - check NGINX_DATA_DIR in proxy/.env and run the initial issuance first (README, SSL Certificate Setup)"
    exit 1
fi
WARN_DAYS="${CERTBOT_EXPIRY_WARN_DAYS:-21}"
case "$WARN_DAYS" in
    ''|*[!0-9]*)
        alert "CERTBOT_EXPIRY_WARN_DAYS must be a whole number of days (got '$WARN_DAYS')"
        exit 1
        ;;
esac
if ! command -v openssl >/dev/null 2>&1; then
    alert "openssl is required for the certificate expiry check but is not installed"
    exit 1
fi

cd "$PROXY_DIR" || {
    alert "could not enter the proxy directory $PROXY_DIR - fix INFRASTRUCTURE_PROXY_DIR or the ExecStart path in certbot-renew.service"
    exit 1
}

# certbot is a profile-guarded one-shot helper: plain `up -d` skips it, so
# every explicit invocation must pass --profile certbot.
if ! docker compose --profile certbot -f docker-compose.proxy.yml run --rm certbot \
    renew --webroot -w /var/www/certbot-challenges --no-random-sleep-on-renew; then
    alert "certificate renewal failed - run manually: cd $PROXY_DIR && docker compose --profile certbot -f docker-compose.proxy.yml run --rm certbot renew"
    exit 1
fi

# Only root (and the root-run nginx/certbot containers) may read ACME account
# data and private keys.
if ! chmod -R go-rwx "$CERT_DIR"; then
    alert "could not restrict permissions of $CERT_DIR to root"
    exit 1
fi

if ! docker exec "$NGINX_CONTAINER" nginx -t; then
    alert "nginx configuration test failed - certificates were renewed but nginx was NOT reloaded"
    exit 1
fi
if ! docker exec "$NGINX_CONTAINER" nginx -s reload; then
    alert "nginx reload failed - renewed certificates are not active yet"
    exit 1
fi

status=0
found=0
for cert in "$CERT_DIR"/live/*/fullchain.pem; do
    [ -f "$cert" ] || continue
    found=$((found + 1))
    if ! openssl x509 -checkend "$((WARN_DAYS * 86400))" -noout -in "$cert" >/dev/null 2>&1; then
        alert "certificate expires within ${WARN_DAYS} days: $cert - check why renewal did not replace it"
        status=1
    fi
done
if [ "$found" -eq 0 ]; then
    echo "WARNING: no certificates found under $CERT_DIR/live (issue the first certificate before relying on renewal)" >&2
fi
exit "$status"
