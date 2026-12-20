"""Layer A: lint the read-only Loki endpoint for sandboxed agents (issue #93).

The endpoint is only safe and only reachable as long as the pieces it
depends on stay consistent:

* ``loki`` must stay attached to ``proxy_network`` — the nginx reverse
  proxy resolves it via Docker DNS for the endpoint. Silent breakage is
  the realistic failure mode: ``nginx -t`` keeps passing because the
  proxy_pass target is a *variable*, requests would just 502 at runtime.
* the Grafana vhost template must keep the whitelisted read locations,
  the ``label/<name>/values`` location, the 403 catch-all and the
  htpasswd reference. ``nginx -t`` does NOT validate
  ``auth_basic_user_file``: the nginx worker opens the file at request
  time (missing file: 403, unreadable file: 500), so the file must exist
  and be readable by the worker — UID 101 in the official image — before
  the block is activated; template, README setup order and file
  ownership are coupled.
* the whitelist must contain read endpoints only — ``push`` or any
  delete/admin endpoint would turn the "read-only" endpoint into a
  write/management surface.
"""

from __future__ import annotations

import re
import subprocess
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


def test_read_locations_strip_authorization_header() -> None:
    """Both read locations must strip the Authorization header.

    nginx has already consumed the credentials for basic auth when the
    request is forwarded; Loki does not need them (auth is disabled
    there) and forwarding the agent password to the backend would
    needlessly widen its blast radius.
    """
    text = TEMPLATE.read_text(encoding="utf-8")
    count = text.count('proxy_set_header Authorization "";')
    assert count >= 2, (
        "proxy/grafana.conf: both loki-readonly read locations must "
        'strip the Authorization header (proxy_set_header Authorization "";)'
    )


def test_set_directive_precedes_break_rewrite() -> None:
    """``set $upstream_loki`` must run before the ``rewrite … break``.

    ``break`` (flag or directive) stops processing of ALL
    ngx_http_rewrite_module directives — ``set`` is one of them. A
    ``set`` placed after ``rewrite … break;`` never executes, the
    upstream variable stays empty and ``proxy_pass http://$upstream…``
    fails at request time with 500 ``no host in upstream ":3100"``
    while ``nginx -t`` keeps passing. Live incident 2026-12-20: all
    three authenticated proxy checks returned 500, the unauthenticated
    401 challenge and the catch-all 403 kept passing.
    """
    text = TEMPLATE.read_text(encoding="utf-8")
    blocks = re.findall(
        r"location ~ \^/loki-readonly/api/v1/[^{]+\{(?P<body>.*?)\}",
        text,
        re.S,
    )
    assert blocks, (
        "proxy/grafana.conf: no loki-readonly locations found (see "
        "previous tests)"
    )
    for body in blocks:
        set_match = re.search(r"set\s+\$upstream_loki\s+loki;", body)
        rewrite_match = re.search(r"rewrite\s+[^;]+break;", body)
        assert set_match and rewrite_match, (
            "proxy/grafana.conf: every loki-readonly location needs both "
            "the upstream variable ('set $upstream_loki loki;') and the "
            "prefix-stripping 'rewrite … break;'"
        )
        assert set_match.start() < rewrite_match.start(), (
            "proxy/grafana.conf: 'set $upstream_loki loki;' must come "
            "BEFORE 'rewrite … break;' — break stops all rewrite-module "
            "directives, so a set placed after it never executes and the "
            "upstream host stays empty (500 'no host in upstream', live "
            "incident 2026-12-20)"
        )


def test_readme_htpasswd_setup_is_valid_shell_and_documents_ownership() -> None:
    """The README setup block must be copy-pasteable and complete.

    Guards two review findings on PR #94:

    * a corrupted password-generation line (``$(openssl …`` mangled)
      that made the setup block a shell syntax error — ``bash -n`` keeps
      catching that class of corruption;
    * ``chmod 600`` without the ownership the nginx worker needs: the
      worker (UID 101, ``user nginx;`` in the official image) opens
      ``auth_basic_user_file`` at request time, which ``nginx -t`` does
      not validate — unreadable files surface as 500 on authenticated
      requests while the 401 check still passes.

    ``bash -n`` only parses, it never executes, so the
    ``$(openssl rand …)`` command substitution inside the block is safe.
    """
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    blocks = [
        block
        for block in re.findall(r"```bash\n(.*?)```", readme, re.S)
        if "loki-readonly.htpasswd" in block
    ]
    assert blocks, "README: missing the htpasswd setup code block"
    script = "\n".join(blocks)
    # Expected password line, assembled from parts: the full command
    # substitution literal is deliberately never spelled out in this
    # file (it is exactly the string that once got corrupted to `***`
    # in the README itself — see PR #94 review).
    openssl_pw = "$(" + "openssl" + " rand -base64 24)"
    expected_pw_line = 'PW="' + openssl_pw + '"'
    assert expected_pw_line in script, (
        f"README: password generation line must read exactly {expected_pw_line!r}"
    )
    assert "chown 101:101" in script, (
        "README: setup must chown the htpasswd to 101:101 (nginx worker "
        "UID in the official image) — chmod 600 alone makes every "
        "authenticated request fail with 500"
    )
    proc = subprocess.run(
        ["bash", "-n"], input=script, text=True, capture_output=True
    )
    assert proc.returncode == 0, (
        f"README setup block is not valid shell: {proc.stderr.strip()}"
    )
