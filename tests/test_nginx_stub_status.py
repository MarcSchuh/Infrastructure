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
* The scrape URI host, the status.conf ``server_name`` and the proxy
  compose's ``NGINX_CONTAINER_NAME`` default are the SAME name in three
  places. Change one without the others and every scrape falls through
  to the default server again (the exact incident above).
* The connection metrics must stay unreachable from the public side:
  ``deny all`` plus allows restricted to the Docker-internal sources
  that actually carry the requests — the scrape arrives over
  proxy_network (Docker's 172.16.0.0/12 pool, live-observed source
  172.21.0.8; nginx is not on monitoring_network, so no 192.168.0.0/16
  allow is needed), and the in-container healthcheck arrives as
  loopback (127.0.0.1 AND ::1 — curl may resolve "localhost" to ::1
  in IPv6-enabled containers). Public clients reach nginx via DNAT and
  keep their original source address, so these ranges are not
  spoofable from outside.
* A fresh README setup must copy every file the nginx.conf template
  ACTIVELY includes into ``${NGINX_DATA_DIR}/config/services-config``.
  The template include is live cargo: a missing file kills the nginx
  container at start (``open() ... failed``) on every from-scratch
  install while CI stays green (review finding on PR #99).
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
README = REPO_ROOT / "README.md"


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


# Docker-internal sources that legitimately reach stub_status: the
# scrape arrives over proxy_network (live-observed source 172.21.0.8,
# inside Docker's 172.16.0.0/12 default pool), the in-container
# healthcheck arrives as loopback — 127.0.0.1 AND ::1: curl resolves
# "localhost" to ::1 in IPv6-enabled containers, and a missing ::1
# allow makes the healthcheck fail with 403 right after rollout
# (caught live in PR #99 review verification).
REQUIRED_ALLOWS = {"127.0.0.1", "::1", "172.16.0.0/12"}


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
    health_block = re.search(
        r"location\s+/health\s*\{(?P<body>.*?)\}", status, re.DOTALL
    )
    if not health_block or "stub_status" not in health_block.group("body"):
        problems.append(
            f"{STATUS_CONF.name}: 'location /health' must serve stub_status "
            "ITSELF — the healthcheck must get a 200 from stub_status, not "
            "pass vacuously on a redirect (curl -f treats 3xx as success)"
        )
    assert not problems, "\n".join(problems)


def test_stub_status_is_denied_to_public_sources():
    """Connection metrics must only be reachable from Docker-internal
    sources; everything else must hit 'deny all'. The allow-list is
    EXACT: adding a range opens the metrics surface and must be a
    conscious decision recorded here (review finding on PR #99: a
    192.168.0.0/16 allow had slipped in although nginx is not on
    monitoring_network — it would have opened the endpoints to arbitrary
    LAN/VPN clients in that range)."""
    status = STATUS_CONF.read_text()
    allows = {a.strip() for a in re.findall(r"allow\s+([^;]+);", status)}

    problems = []
    if "deny all;" not in status:
        problems.append(f"{STATUS_CONF.name}: no 'deny all;' fallback")
    if missing := (REQUIRED_ALLOWS - allows):
        problems.append(
            f"{STATUS_CONF.name}: allow-list misses {sorted(missing)} — "
            "the scrape would be denied (403) when it arrives over that "
            "Docker pool"
        )
    if extra := (allows - REQUIRED_ALLOWS):
        problems.append(
            f"{STATUS_CONF.name}: allow-list is broader than needed: "
            f"{sorted(extra)} — every range here opens /nginx_status "
            "and /health to that whole address space; if a scrape really "
            "arrives from a new pool, add it here AND to REQUIRED_ALLOWS "
            "deliberately"
        )
    assert not problems, "\n".join(problems)


def test_scrape_host_matches_proxy_container_name_default():
    """Scrape URI host, server_name and the NGINX_CONTAINER_NAME default
    are one name in three places — change them together or not at all.

    The exporter resolves and sends the proxy's *container name* as
    Host header. If someone changes the default in
    proxy/docker-compose.proxy.yml without updating the scrape URI and
    the status.conf server_name, every scrape falls through to the
    default server again — the exact incident this file guards against.
    The coupling predates this PR; the active include is what makes it
    load-bearing, so the test turns the silent breakage into a red CI.
    """
    m = re.search(
        r"NGINX_CONTAINER_NAME:-([A-Za-z0-9_.-]+)\}", PROXY_COMPOSE.read_text()
    )
    assert m, "proxy compose: no NGINX_CONTAINER_NAME default found"
    default_name = m.group(1)

    host, _ = _exporter_scrape_uri()
    assert host == default_name, (
        f"scrape URI host '{host}' != NGINX_CONTAINER_NAME default "
        f"'{default_name}' — update scrape URI, status.conf server_name "
        "and the compose default together"
    )
    status = STATUS_CONF.read_text()
    assert any(
        default_name in names.split()
        for names in re.findall(r"server_name\s+([^;]+);", status)
    ), (
        f"{STATUS_CONF.name}: server_name misses the container-name default "
        f"'{default_name}'"
    )


def test_readme_copies_every_included_services_config():
    """Fresh-setup guard (review finding on PR #99): every file the
    nginx.conf template ACTIVELY includes must appear in the README's
    copy block. A missing cp kills the nginx container at start on a
    from-scratch install while CI stays green."""
    conf = NGINX_CONF.read_text()
    readme = README.read_text()

    included = set()
    for line in conf.splitlines():
        if line.strip().startswith("#"):
            continue
        m = re.match(
            r"\s*include\s+/etc/nginx/services-config/([^;]+);", line
        )
        if m:
            included.add(m.group(1))

    problems = []
    for name in sorted(included):
        target = (
            f"cp ./proxy/{name} ${{NGINX_DATA_DIR}}/config/services-config"
        )
        if target not in readme:
            problems.append(
                f"README.md: missing '{target}' — nginx.conf includes "
                f"{name}; a fresh setup dies at nginx start "
                "(open() failed)"
            )
    assert not problems, "\n".join(problems)
