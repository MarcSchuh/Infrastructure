"""Layer A: keep the nginx_exporter stub_status wiring consistent.

Live incident 2026-12-20: ``monitoring_nginx_exporter`` logged one
``error getting stats`` line per Prometheus scrape — every 15s, ~20 per
5-minute window, ~5,760/day — because the proxy answered
``/nginx_status`` with 301 -> 404: ``proxy/status.conf`` ships a
stub_status server block, but the include in ``proxy/nginx.conf`` was
commented out, and even enabled as-is it would not have matched — the
exporter sends ``Host: nginx_reverse_proxy`` while the block only
declared ``server_name localhost``.

The pieces that must stay coupled (all break silently — nginx -t is
green for every one of these failures):

* ``proxy/nginx.conf`` must ACTIVELY include status.conf. A commented
  include passes every syntax check and the exporter 404s forever.
* status.conf must serve the path the exporter scrapes (parsed from the
  compose ``-nginx.scrape-uri`` flag) under a ``server_name`` matching
  that URI's host — and ``localhost``, because the proxy's own
  healthcheck (``curl -f http://localhost/health``) resolves there.
  Note curl -f treats 3xx as success, so a missing /health location
  keeps the healthcheck green via a stray redirect — it must serve
  stub_status itself, not just "not fail".
* The connection metrics must stay unreachable from the public side:
  ``deny all`` plus allows restricted to the Docker-internal pools that
  actually carry the scrape (proxy_network lives in 172.16.0.0/12,
  monitoring_network in 192.168.0.0/16, and the in-container healthcheck
  arrives as 127.0.0.1). Public clients reach nginx via DNAT and keep
  their original source address, so these ranges are not spoofable
  from outside.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]

MONITORING_CONF_REL = "monitoring/docker-compose.monitoring.yml"
MONITORING_COMPOSE = REPO_ROOT / "monitoring" / "docker-compose.monitoring.yml"
PROXY_COMPOSE = REPO_ROOT / "proxy" / "docker-compose.proxy.yml"
NGINX_CONF = REPO_ROOT / "proxy" / "nginx.conf"
STATUS_CONF = REPO_ROOT / "proxy" / "status.conf"


def _exporter_scrape_uri() -> tuple[str, str]:
    """Return (host, path) of the -nginx.scrape-uri the exporter uses."""
    compose = yaml.safe_load(MONITORING_COMPOSE.read_text())
    command = compose["services"]["nginx_exporter"]["command"]
    for arg in [str(a) for a in command]:
        if arg.startswith("-nginx.scrape-uri="):
            rest = arg.split("=", 1)[1].partition("://")[2]
            authority, _, path = rest.partition("/")
            return authority, "/" + path
    raise AssertionError(
        f"{MONITORING_CONF_REL}: nginx_exporter has no -nginx.scrape-uri flag"
    )


# Docker-internal address pools observed live on this host. The scrape
# can arrive over either shared network; 127.0.0.1 is the in-container
# healthcheck.
REQUIRED_ALLOWS = {"127.0.0.1", "172.16.0.0/12", "192.168.0.0/16"}


def _active_lines(text: str):
    """Yield non-comment, non-empty lines."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            yield stripped


def test_status_conf_is_actively_included():
    """A commented include passes nginx -t and the exporter 404s forever."""
    problems = []
    for line in NGINX_CONF.read_text().splitlines():
        if "status.conf" in line and not line.strip().startswith("#"):
            break
    else:
        problems.append(
            f"{NGINX_CONF.name}: no ACTIVE include of status.conf "
            "(the stub_status server block is dead code while the "
            "include is commented out — live incident 2026-12-20: "
            "every exporter scrape answered 301->404)"
        )
    assert not problems, "\n".join(problems)


def test_stub_status_serves_the_exporters_scrape_uri():
    """status.conf must answer the exact host+path the exporter scrapes."""
    host, path = _exporter_scrape_uri()
    status = STATUS_CONF.read_text()

    problems = []
    server_names = re.findall(r"server_name\s+([^;]+);", status)
    if not any(
        host in names.split() for names in server_names
    ):
        problems.append(
            f"{STATUS_CONF.name}: no 'server_name' containing '{host}' — "
            f"the exporter scrapes with 'Host: {host}' and the request "
            "would fall through to the default server"
        )
    if not re.search(
        rf"location\s+{re.escape(path)}\s*\{{", status
    ):
        problems.append(
            f"{STATUS_CONF.name}: no 'location {path}' matching the "
            f"exporter scrape URI path"
        )
    if "stub_status" not in status:
        problems.append(f"{STATUS_CONF.name}: no stub_status directive")
    assert not problems, "\n".join(problems)


def test_stub_status_serves_the_proxy_healthcheck():
    """The proxy healthcheck (Host: localhost, /health) must land on
    stub_status, not on a stray redirect (curl -f treats 3xx as OK)."""
    compose = yaml.safe_load(PROXY_COMPOSE.read_text())
    test = compose["services"]["nginx"]["healthcheck"]["test"]
    joined = " ".join(str(t) for t in test)
    status = STATUS_CONF.read_text()

    problems = []
    if "http://localhost/health" not in joined:
        problems.append(
            f"{PROXY_COMPOSE.name}: proxy healthcheck changed — update "
            "this test and status.conf together"
        )
    if not any(
        "localhost" in names.split()
        for names in re.findall(r"server_name\s+([^;]+);", status)
    ):
        problems.append(
            f"{STATUS_CONF.name}: no 'server_name' containing 'localhost' "
            "for the proxy healthcheck"
        )
    if not re.search(r"location\s+/health\s*\{", status):
        problems.append(
            f"{STATUS_CONF.name}: no 'location /health' for the proxy "
            "healthcheck"
        )
    assert not problems, "\n".join(problems)


def test_stub_status_is_denied_to_public_sources():
    """Connection metrics must only be reachable from Docker-internal
    sources; everything else must hit 'deny all'."""
    status = STATUS_CONF.read_text()
    allows = set(re.findall(r"allow\s+([^;]+);", status))

    problems = []
    if "deny all;" not in status:
        problems.append(f"{STATUS_CONF.name}: no 'deny all;' fallback")
    missing = REQUIRED_ALLOWS - {a.strip() for a in allows}
    if missing:
        problems.append(
            f"{STATUS_CONF.name}: allow-list misses {sorted(missing)} — "
            "the scrape would be denied (403) when it arrives over that "
            "Docker pool"
        )
    assert not problems, "\n".join(problems)
