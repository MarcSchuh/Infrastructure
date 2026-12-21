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
* ``--add-host`` entries for every *static* upstream hostname referenced via
  ``proxy_pass http://<host>:...``, because nginx resolves static upstream
  hostnames at config load time. Variable upstreams (``proxy_pass
  http://$upstream...``) are resolved at request time through the Docker DNS
  resolver and therefore need no load-time host entries.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import REPO_ROOT

# Pinned by digest so a mutated or re-pushed tag cannot change what the
# tests validate. Matches the production default from proxy/env.example
# (NGINX_VERSION=stable).
NGINX_IMAGE = "nginx:stable@sha256:2ece2c0e9b7e6585b9877609bb3d843d8fd336abc61a05b5b11661e313fdc442"

CERT_RE = re.compile(r"^\s*ssl_certificate\s+(\S+);", re.MULTILINE)
CERT_KEY_RE = re.compile(r"^\s*ssl_certificate_key\s+(\S+);", re.MULTILINE)
UPSTREAM_RE = re.compile(r"proxy_pass\s+https?://([^:/\s$][^:/\s]*)")
INCLUDE_RE = re.compile(r"^\s*include\s+/etc/nginx/services-config/(\S+);", re.MULTILINE)

PROXY_DIR = Path(__file__).resolve().parents[1] / "proxy"
SERVICE_CONFS = [
    "jitsi.conf",
    "wordpress.conf",
    "nextcloud.conf",
    "collabora.conf",
    "grafana.conf",
    "status.conf",
]
PROXY_CONFS = ["nginx.conf", *SERVICE_CONFS]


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


# ---------------------------------------------------------------------------
# Layer A: every upstream that points at a Compose service must be resolved
# dynamically through Docker's embedded DNS at request time. Static
# ``proxy_pass http://<service>:<port>`` resolves once at config load and
# keeps dialing the old container IP after a recreate (silent 502s, #59).
# ---------------------------------------------------------------------------


def compose_service_names() -> set[str]:
    """Service names and default container names from all stack compose files."""
    names: set[str] = set()
    for compose_file in sorted(REPO_ROOT.glob("*/docker-compose*.yml")):
        if compose_file.name.endswith(".local.yml"):
            continue
        doc = yaml.safe_load(compose_file.read_text()) or {}
        for service_name, service in (doc.get("services") or {}).items():
            names.add(service_name)
            container_name = (service or {}).get("container_name")
            if isinstance(container_name, str):
                # Resolve ${VAR:-default} to its default value.
                match = re.fullmatch(r"\$\{\w+:-([^}]+)\}", container_name)
                if match:
                    names.add(match.group(1))
                elif "${" not in container_name:
                    names.add(container_name)
    return names


class ConfScope:
    def __init__(self, kind: str, header: str, parent: "ConfScope | None") -> None:
        self.kind = kind
        self.header = header
        self.parent = parent
        self.directives: list[str] = []
        self.children: list[ConfScope] = []

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def chain(self):
        node: ConfScope | None = self
        while node is not None:
            yield node
            node = node.parent


def parse_conf(text: str) -> ConfScope:
    root = ConfScope("file", "", None)
    current = root
    for raw_line in text.splitlines():
        if raw_line.lstrip().startswith("#"):
            continue
        line = raw_line.strip()
        if not line:
            continue
        if line.endswith("{"):
            header = line[:-1].strip()
            kind = header.split()[0] if header else ""
            scope = ConfScope(kind, header, current)
            current.children.append(scope)
            current = scope
        elif line == "}":
            assert current.parent is not None, "unbalanced nginx config braces"
            current = current.parent
        else:
            current.directives.append(line)
    assert current is root, "unbalanced nginx config braces"
    return root


def scope_directives(scope: ConfScope, name: str) -> list[str]:
    return [
        line
        for line in scope.directives
        if line.split(None, 1)[0] == name
    ]


def test_proxy_pass_to_compose_service_uses_variable_and_resolver():
    services = compose_service_names()
    assert {"nextcloud_app", "nextcloud_whiteboard", "wordpress", "web", "grafana"} <= services

    problems: list[str] = []
    seen_proxy_pass = 0
    for conf_name in PROXY_CONFS:
        text = (PROXY_DIR / conf_name).read_text()
        root = parse_conf(text)
        for scope in root.walk():
            for directive in scope_directives(scope, "proxy_pass"):
                seen_proxy_pass += 1
                line = conf_name + ": " + directive
                target = directive.split(None, 1)[1].rstrip(";")
                match = re.fullmatch(r"https?://([A-Za-z0-9_.-]+)(?::\d+)?(?:/.*)?", target)
                if match and match.group(1) in services:
                    problems.append(
                        f"{line} uses a static Compose upstream '{match.group(1)}' "
                        "(resolved only at config load; use a variable upstream)"
                    )
                    continue
                var_match = re.fullmatch(r"https?://\$(\w+)(?::\d+)?", target)
                if not var_match:
                    continue
                var_name = var_match.group(1)
                # With a variable in proxy_pass, a URI part would replace the
                # original request URI instead of preserving it. Prefix
                # stripping belongs in an explicit rewrite.
                if "/" in target.split(var_name, 1)[1]:
                    problems.append(f"{line} has a URI part with a variable upstream")
                set_re = re.compile(rf"set\s+\${re.escape(var_name)}\s+([A-Za-z0-9_.-]+);$")
                definitions = [
                    set_re.match(d).group(1)
                    for node in scope.chain()
                    for d in scope_directives(node, "set")
                    if set_re.match(d)
                ]
                if not definitions:
                    problems.append(f"{line}: variable ${var_name} is never set")
                elif not any(host in services for host in definitions):
                    problems.append(
                        f"{line}: ${var_name} resolves to {definitions}, not a Compose service"
                    )
                resolvers = [
                    d
                    for node in scope.chain()
                    for d in scope_directives(node, "resolver")
                ]
                if not any(
                    re.search(r"\b127\.0\.0\.11\b", d)
                    and "valid=10s" in d
                    and "ipv6=off" in d
                    for d in resolvers
                ):
                    problems.append(
                        f"{line}: no reachable 'resolver 127.0.0.11 valid=10s ipv6=off' "
                        "in location/server/http context"
                    )
    assert seen_proxy_pass > 0
    assert not problems, "\n".join(problems)


def test_ssl_params_has_no_obsolete_ocsp_stapling_or_public_resolver():
    """Let's Encrypt ended OCSP in 2025 (issue #75): obsolete stapling
    directives and the now-unused public OCSP resolver must stay removed,
    while Docker's embedded resolver must not leak into this shared file."""
    text = (PROXY_DIR / "ssl-params.conf").read_text()
    active = active_text(text)
    for obsolete in (
        "ssl_stapling",
        "ssl_stapling_verify",
        "ssl_stapling_file",
        "ssl_stapling_responder",
        "ssl_trusted_certificate",
    ):
        assert obsolete not in active, f"{obsolete} must stay removed from ssl-params.conf"
    assert "resolver " not in active, "OCSP resolver has no consumer left in ssl-params.conf"
    assert "resolver_timeout " not in active
    assert "127.0.0.11" not in active
    # The rest of the TLS/security baseline stays intact.
    for directive in (
        "ssl_protocols TLSv1.2 TLSv1.3;",
        "ssl_session_tickets off;",
        "Strict-Transport-Security",
    ):
        assert directive in active, f"ssl-params.conf lost {directive!r}"


def test_wordpress_acme_challenge_is_reachable_before_https_redirect():
    """#29: the HTTP vhost must serve the ACME challenge path *before* any
    redirect. A server-level ``return 301`` runs in the rewrite phase before
    location selection and swallows ``/.well-known/acme-challenge/`` too;
    the redirect belongs inside ``location /`` so certificate issuance can
    complete."""
    root = parse_conf((PROXY_DIR / "wordpress.conf").read_text())
    servers = [scope for scope in root.children if scope.kind == "server"]
    assert len(servers) == 1, "expected exactly one active HTTP server block"
    server = servers[0]

    acme = [
        scope
        for scope in server.children
        if scope.kind == "location"
        and ".well-known/acme-challenge/" in scope.header
    ]
    assert len(acme) == 1, "wordpress vhost must define the ACME location"
    assert "root /var/www/certbot-challenges/;" in acme[0].directives

    assert not [
        directive
        for directive in server.directives
        if directive.startswith("return ")
    ], "wordpress.conf must not return at server level (breaks ACME)"

    root_locations = [
        scope
        for scope in server.children
        if scope.kind == "location" and scope.header == "location /"
    ]
    assert len(root_locations) == 1
    assert any(
        directive.startswith("return 301 https://")
        for directive in root_locations[0].directives
    ), "the HTTPS redirect must live inside location /"
