"""Layer A: lint the read-only Loki endpoint for sandboxed agents (issue #93).

The endpoint is only safe and only reachable as long as the pieces it
depends on stay consistent:

* ``loki`` must stay attached to ``proxy_network`` — the nginx reverse
  proxy resolves it via Docker DNS for the endpoint. Silent breakage is
  the realistic failure mode: ``nginx -t`` keeps passing because the
  proxy_pass target is a *variable*, requests would just 502 at runtime.
* the Grafana vhost template must keep the whitelisted read locations,
  the ``label/<name>/values`` location, the 403 catch-all and the
  htpasswd reference. nginx refuses to load the config if the htpasswd
  file referenced by ``auth_basic_user_file`` is missing, so the template
  and the README setup order are coupled.
* the whitelist must contain read endpoints only — ``push`` or any
  delete/admin endpoint would turn the "read-only" endpoint into a
  write/management surface.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]

COMPOSE = REPO_ROOT / "monitoring" / "docker-compose.monitoring.yml"
TEMPLATE = REPO_ROOT / "proxy" / "grafana.conf"

# The only Loki endpoints the proxy may pass through. Everything else
# under /loki-readonly/ must answer 403 (see the catch-all location).
EXPECTED_WHITELIST = {
    "query",
    "query_range",
    "labels",
    "series",
    "index/stats",
    "format_query",
}

# Endpoints that must never appear in the whitelist.
FORBIDDEN_ENDPOINTS = ("push", "delete", "admin")


def test_loki_attached_to_proxy_network() -> None:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    networks = compose["services"]["loki"]["networks"]
    assert "proxy_network" in networks, (
        "monitoring/docker-compose.monitoring.yml: loki must stay attached "
        "to proxy_network - the nginx reverse proxy resolves it via Docker "
        "DNS for the read-only agent endpoint; without the attachment the "
        "endpoint 502s at runtime while nginx -t keeps passing"
    )


def test_template_has_readonly_locations() -> None:
    """The Grafana vhost template carries all three endpoint pieces.

    Read locations (whitelist + label values), the 403 catch-all and the
    htpasswd reference. The blocks live commented in the template until
    the rollout activates the 443 server block, so every check tolerates
    comment prefixes.
    """
    text = TEMPLATE.read_text(encoding="utf-8")

    # Whitelisted read endpoints.
    match = re.search(r"\^/loki-readonly/api/v1/\((?P<list>[^)]+)\)\$", text)
    assert match, (
        "proxy/grafana.conf: missing the /loki-readonly/api/v1/ "
        "whitelist location (read-only agent endpoint, issue #93)"
    )
    listed = {item.strip() for item in match["list"].split("|")}
    assert listed == EXPECTED_WHITELIST, (
        f"proxy/grafana.conf: whitelist mismatch (found {sorted(listed)}, "
        f"expected exactly {sorted(EXPECTED_WHITELIST)})"
    )

    # Label values endpoint (dynamic middle segment).
    assert re.search(r"loki-readonly/api/v1/label/\[\^/\]\+/values\$", text), (
        "proxy/grafana.conf: missing the label/<name>/values read location"
    )

    # Catch-all: everything else under the prefix is 403.
    assert re.search(
        r"location\s+/loki-readonly/\s*\{[^}]*return\s+403", text
    ), (
        "proxy/grafana.conf: missing the 403 catch-all location for "
        "everything under /loki-readonly/ (write/delete/admin endpoints)"
    )

    # Basic auth against the htpasswd inside the mounted services-config.
    assert "auth_basic" in text, (
        "proxy/grafana.conf: the read locations must require basic auth "
        "(Loki has no native auth)"
    )
    assert re.search(
        r"auth_basic_user_file\s+\S*loki-readonly\.htpasswd", text
    ), (
        "proxy/grafana.conf: auth_basic_user_file must point at "
        "loki-readonly.htpasswd (shipped via the mounted services-config "
        "directory, never via the repo)"
    )


def test_whitelist_has_no_write_endpoints() -> None:
    """Guard the read-only promise: no push/delete/admin in the whitelist."""
    text = TEMPLATE.read_text(encoding="utf-8")
    match = re.search(r"\^/loki-readonly/api/v1/\((?P<list>[^)]+)\)\$", text)
    if match is None:
        assert False, "whitelist location missing (see previous test)"
    listed = {item.strip() for item in match["list"].split("|")}
    for endpoint in FORBIDDEN_ENDPOINTS:
        assert endpoint not in listed, (
            f"proxy/grafana.conf: {endpoint!r} must never be whitelisted - "
            "the agent endpoint is read-only by design (issue #93)"
        )
