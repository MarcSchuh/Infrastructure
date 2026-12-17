"""Layer C: validate the nginx configuration with ``nginx -t`` inside the
official nginx image.

Two checks:

1. The full tree as it ships: ``proxy/nginx.conf`` with its active includes
   (services-config/*), mirroring the deployment described in the README.
2. Each service config individually (jitsi, wordpress, nextcloud, grafana,
   status) wrapped in a minimal ``http`` context, so commented-out-in-main
   configs are validated too before users enable them.

The test harness provides:

* self-signed certificates at every path referenced by an *active*
  ``ssl_certificate``/``ssl_certificate_key`` directive (e.g. the literal
  ``/etc/letsencrypt/live/<meet.example.com>/`` path in jitsi.conf)
* ``--add-host`` entries for every upstream hostname referenced via
  ``proxy_pass http://<host>:...`` (e.g. ``web``), because nginx resolves
  upstream hostnames at config load time.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

# Pinned by digest so a mutated or re-pushed tag cannot change what the
# tests validate. Matches the production default from proxy/env.example
# (NGINX_VERSION=stable).
NGINX_IMAGE = "nginx:stable@sha256:2ece2c0e9b7e6585b9877609bb3d843d8fd336abc61a05b5b11661e313fdc442"

CERT_RE = re.compile(r"^\s*ssl_certificate\s+(\S+);", re.MULTILINE)
CERT_KEY_RE = re.compile(r"^\s*ssl_certificate_key\s+(\S+);", re.MULTILINE)
UPSTREAM_RE = re.compile(r"proxy_pass\s+https?://([^:/\s]+)")
INCLUDE_RE = re.compile(r"^\s*include\s+/etc/nginx/services-config/(\S+);", re.MULTILINE)

PROXY_DIR = Path(__file__).resolve().parents[1] / "proxy"
SERVICE_CONFS = [
    "jitsi.conf",
    "wordpress.conf",
    "nextcloud.conf",
    "grafana.conf",
    "status.conf",
]


def active_text(*texts: str) -> str:
    """Strip comment lines so directives that are commented out (SSL parts
    that users enable later) do not pull requirements into the harness."""
    lines = []
    for text in texts:
        for line in text.splitlines():
            if not line.lstrip().startswith("#"):
                lines.append(line)
    return "\n".join(lines)


def generate_certificate(cert_path: Path, key_path: Path) -> None:
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "2",
            "-subj",
            "/CN=infrastructure-test",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"openssl failed: {result.stderr}"


class NginxTree:
    """Temporary directory laid out like the deployment described in the
    README (nginx.conf + includes + letsencrypt certs)."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.base.mkdir(parents=True)
        for name in ("security-headers.conf", "ssl-params.conf"):
            shutil.copy(PROXY_DIR / name, base / name)
        self.services_config = base / "services-config"
        self.services_config.mkdir()

    def add_service_conf(self, name: str) -> None:
        shutil.copy(PROXY_DIR / name, self.services_config / name)

    def write_main_conf(self, text: str) -> None:
        (self.base / "nginx.conf").write_text(text)

    def provision_requirements(self, *conf_texts: str) -> list[str]:
        """Create certificates and return the upstream hostnames for all
        active SSL/upstream directives in the given texts. Each certificate
        and its key are generated as ONE matching pair; the key is written
        to the path the config's own ssl_certificate_key directive uses
        (if it lives in the same directory), otherwise next to the cert as
        privkey.pem."""
        text = active_text(*conf_texts)
        cert_targets = CERT_RE.findall(text)
        key_targets = {
            target.rsplit("/", 1)[0]: target for target in CERT_KEY_RE.findall(text)
        }
        for cert_target in cert_targets:
            assert cert_target.startswith("/etc/"), cert_target
            cert_path = self.base / cert_target[len("/etc/") :]
            key_target = key_targets.get(cert_target.rsplit("/", 1)[0])
            if key_target is not None:
                key_path = self.base / key_target[len("/etc/") :]
            else:
                key_path = cert_path.parent / "privkey.pem"
            generate_certificate(cert_path, key_path)
        return sorted(set(UPSTREAM_RE.findall(text)))


def run_nginx_t(docker_cmd: str, tree: NginxTree, hosts: list[str]) -> None:
    volumes = [
        "-v",
        f"{tree.base / 'nginx.conf'}:/etc/nginx/nginx.conf:ro",
        "-v",
        f"{tree.base / 'security-headers.conf'}:/etc/nginx/security-headers.conf:ro",
        "-v",
        f"{tree.base / 'ssl-params.conf'}:/etc/nginx/ssl-params.conf:ro",
        "-v",
        f"{tree.services_config}:/etc/nginx/services-config:ro",
    ]
    cmd = [docker_cmd, "run", "--rm"]
    for host in hosts:
        cmd += ["--add-host", f"{host}:127.0.0.1"]
    cmd += volumes
    if (tree.base / "letsencrypt").is_dir():
        cmd += ["-v", f"{tree.base / 'letsencrypt'}:/etc/letsencrypt:ro"]
    cmd += [NGINX_IMAGE, "nginx", "-t"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode == 0, f"nginx -t failed:\n{result.stdout}\n{result.stderr}"


@pytest.fixture
def full_tree(tmp_path: Path) -> tuple[NginxTree, list[str]]:
    """The shipped default: nginx.conf plus all service configs (as the
    README's cp commands deploy them)."""
    tree = NginxTree(tmp_path / "nginx-tree")
    for name in SERVICE_CONFS:
        tree.add_service_conf(name)
    tree.write_main_conf((PROXY_DIR / "nginx.conf").read_text())

    main_conf = (PROXY_DIR / "nginx.conf").read_text()
    included = INCLUDE_RE.findall(active_text(main_conf))
    conf_texts = [main_conf] + [
        (PROXY_DIR / name).read_text() for name in included
    ]
    hosts = tree.provision_requirements(*conf_texts)
    return tree, hosts


def test_shipped_nginx_config_valid(docker_cmd: str, full_tree: tuple[NginxTree, list[str]]) -> None:
    tree, hosts = full_tree
    run_nginx_t(docker_cmd, tree, hosts)


@pytest.mark.parametrize("conf_name", SERVICE_CONFS)
def test_service_conf_valid(docker_cmd: str, tmp_path: Path, conf_name: str) -> None:
    """Each service config must be syntactically valid on its own, so users
    can enable it in nginx.conf without surprises."""
    tree = NginxTree(tmp_path / "nginx-tree")
    tree.add_service_conf(conf_name)
    conf_text = (PROXY_DIR / conf_name).read_text()
    main_conf = (
        "events { worker_connections 256; }\n"
        "http {\n"
        "  include /etc/nginx/security-headers.conf;\n"
        "  include /etc/nginx/services-config/" + conf_name + ";\n"
        "}\n"
    )
    tree.write_main_conf(main_conf)
    hosts = tree.provision_requirements(main_conf, conf_text)
    run_nginx_t(docker_cmd, tree, hosts)
