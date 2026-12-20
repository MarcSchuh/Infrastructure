"""Layer A: Collabora (Nextcloud Office) reverse-proxy path and docs (#83).

The compose service already existed; this guards the repo-side vhost (office
hostname placeholder, variable upstream through Docker DNS, WebSocket headers,
generous timeouts, TLS termination) and the README setup/WOPI wiring so a
from-scratch rebuild restores Nextcloud Office functionality.
"""

from __future__ import annotations

import re

import yaml

from conftest import REPO_ROOT

PROXY_DIR = REPO_ROOT / "proxy"
COLLABORA_CONF = PROXY_DIR / "collabora.conf"
NGINX_MAIN = PROXY_DIR / "nginx.conf"
README = REPO_ROOT / "README.md"


def test_office_vhost_exists_and_uses_repo_conventions():
    assert COLLABORA_CONF.is_file()
    text = COLLABORA_CONF.read_text()
    assert "server_name office.<your-domain>;" in text
    assert "listen 80;" in text and "listen 443 ssl;" in text
    assert "include /etc/nginx/ssl-params.conf;" in text
    assert "ssl_certificate /etc/letsencrypt/live/office.<your-domain>/fullchain.pem;" in text
    assert "ssl_certificate_key /etc/letsencrypt/live/office.<your-domain>/privkey.pem;" in text
    # #59/#70 convention: variable upstream + Docker embedded DNS.
    assert "resolver 127.0.0.11 valid=10s ipv6=off;" in text
    assert "set $upstream_collabora collabora;" in text
    assert "proxy_pass http://$upstream_collabora:9980;" in text
    # coolwsd upstream requirements: HTTP/1.1, WebSocket upgrade, timeouts.
    assert "proxy_http_version 1.1;" in text
    assert "proxy_set_header Upgrade $http_upgrade;" in text
    assert 'proxy_set_header Connection "Upgrade";' in text
    for directive in ("proxy_read_timeout", "proxy_send_timeout", "proxy_connect_timeout"):
        match = re.search(rf"{directive}\s+(\d+)s;", text)
        assert match and int(match.group(1)) >= 3600, f"{directive} must be generous"
    # No static upstream host left behind.
    assert not re.search(r"proxy_pass\s+https?://collabora", text)
    # ACME HTTP block present for certificate issuance/renewal.
    assert "/.well-known/acme-challenge/" in text


def test_office_location_declares_its_own_headers_without_frame_options():
    """The office location must not inherit X-Frame-Options SAMEORIGIN.

    nginx add_header inheritance is all-or-nothing per level: by declaring
    its own header set the location drops the server-level set from the
    shared ssl-params.conf include. X-Frame-Options would block the
    cross-origin Nextcloud iframe that is the core use case (coolwsd
    authorizes framing via its CSP frame-ancestors instead); HSTS and
    nosniff are repeated so the hardening baseline stays.
    """
    text = COLLABORA_CONF.read_text()
    https_server = text.split("listen 443 ssl;", 1)[1]
    assert "location / {" in https_server
    location = https_server.split("location / {", 1)[1].split("\n  }", 1)[0]
    add_headers = re.findall(r"^\s*add_header\s+([A-Za-z0-9-]+)", location, re.M)
    assert add_headers, "office location must declare its own add_header set"
    assert "X-Frame-Options" not in add_headers, (
        "X-Frame-Options on the office vhost blocks the cross-origin Nextcloud iframe"
    )
    assert "Strict-Transport-Security" in add_headers, (
        "HSTS must be repeated in the location's own header set"
    )
    assert "X-Content-Type-Options" in add_headers, (
        "nosniff must be repeated in the location's own header set"
    )


def test_nginx_main_mentions_office_vhost_and_compose_contract():
    main = NGINX_MAIN.read_text()
    assert "services-config/collabora.conf" in main
    doc = yaml.safe_load((REPO_ROOT / "nextcloud" / "docker-compose.nextcloud.yml").read_text())
    collabora = doc["services"]["collabora"]
    assert "proxy_network" in collabora["networks"]
    assert collabora["expose"] == ["9980"]
    assert not collabora.get("ports"), "collabora must never publish a host port"
    env = " ".join(collabora.get("environment") or [])
    assert "domain=${NEXTCLOUD_DOMAIN}" in env
    assert "ssl.enable=false" in env and "ssl.termination=true" in env
    assert "cookie" not in str(collabora.get("environment")).lower()


def test_readme_documents_collabora_setup_and_wopi_wiring():
    readme = README.read_text()
    assert "# Collabora (Nextcloud Office) Setup" in readme
    for needle in (
        "proxy/collabora.conf",
        "office.<your-domain>",
        "NEXTCLOUD_DOMAIN",
        "proxy_network",
        "9980",
        "richdocuments",
        "wopi_url",
        "allowed_frame_ancestors",
        "nginx -t",
        "/hosting/capabilities",
        "New document",
        "Test document" if "Test document" in readme else "test document",
    ):
        assert needle in readme, f"README missing Collabora doc item {needle!r}"
    # Public repo: no personal domains / real hostnames in the new section.
    section = readme.split("# Collabora (Nextcloud Office) Setup", 1)[1].split("# Watchtower Setup", 1)[0]
    assert "office.<your-domain>" in section
    assert not re.search(r"https?://[a-z0-9.-]+\.(?:de|com|net|org)\b", section.replace("example.com", "").replace("example.org", ""))
