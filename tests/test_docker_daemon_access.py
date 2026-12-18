"""Layer A: Docker daemon access policy for issue #25.

Any container that can reach the Docker API is effectively host root - a
``:ro`` mount does not make the API read-only. No compose service may mount
the Docker socket (or /run, /var/run or any other parent directory of it).
The single sanctioned exception: the Watchtower stack's filtering
docker-socket-proxy (PR #57) may bind the socket file itself, read-only;
parent directories of the socket are never excepted.
mount the host root filesystem without masking ``/run`` in that view, or
install packages at container start (the historical offenders: certbot and
certbot-renew with ``apk add docker-cli`` + socket, cAdvisor's /var/run
mount). The socket rule also covers non-canonical socket paths
(/run/docker/docker.sock), env-var indirection (sources are resolved via
the stack's env.example; SOCK-named variables and container-side
/var/run/docker.sock targets are forbidden), and host root reached through
/proc/<pid>/root. Package installs are banned in entrypoint, command and
healthcheck. Tests also pin the host-side replacement (renewal timer incl.
its daily cadence, script, and the certbot data mount modes).
"""

from __future__ import annotations

import re

import yaml

from conftest import REPO_ROOT, iter_compose_files

# /var/run is normally a symlink to /run: guard both aliases and all their
# parent directories.
DOCKER_SOCKETS = ("/var/run/docker.sock", "/run/docker.sock")

# Any *.sock under /run or /var/run, at any depth - also non-canonical
# paths such as /run/docker/docker.sock and the same file via
# /proc/<pid>/root.
SOCK_FILE_RE = re.compile(r"(?:^|/)(?:var/)?run/.+\.sock$")

# Host root filesystem reached through procfs.
PROC_ROOT_RE = re.compile(r"^/proc/\d+/root/?$")

# Bind sources like ${DOCKER_SOCK} are not verifiably safe.
SOCK_VAR_RE = re.compile(r"\$\{?[A-Za-z_]*(?:SOCKET|SOCK)", re.IGNORECASE)

# The only sanctioned socket consumer (see module docstring).
SOCKET_PROXY_IMAGE_RE = re.compile(r"docker-socket-proxy", re.IGNORECASE)

ENV_VALUE_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")

# Commands that install packages at container runtime (options such as
# `--no-cache` or `-y` may appear between the tool and the subcommand).
PACKAGE_INSTALL_RE = re.compile(
    r"\b(?:apk|apt-get|apt|yum|dnf|pip3?|npm)\b[^\n;&|]*\b(?:add|install)\b"
)


def load_services():
    for compose_file in iter_compose_files(REPO_ROOT):
        doc = yaml.safe_load(compose_file.read_text()) or {}
        for service_name, service in (doc.get("services") or {}).items():
            yield compose_file, service_name, service


def load_env_example(stack_dir: Path) -> dict:
    env_file = stack_dir / "env.example"
    values = {}
    if not env_file.exists():
        return values
    for line in env_file.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def resolve_source(source: str, env: dict) -> str:
    """Resolve ${VAR}/${VAR:-default} in a bind source via the stack's
    env.example. Unresolvable variables are left in place - the literal
    pattern rules below still apply to the remaining text."""
    def repl(match):
        var, default = match.group(1), match.group(2)
        if var in env and env[var]:
            return env[var]
        if default is not None:
            return default
        return match.group(0)
    return ENV_VALUE_RE.sub(repl, source)


def is_socket_bind(source: str, target: str, env: dict) -> bool:
    """True if this bind mounts a Unix socket (or a parent directory of the
    canonical Docker socket), no matter which alias or env indirection is
    used. The container-side target counts too: `${DOCKER_SOCK}:/var/run/docker.sock`
    is the common copy-paste idiom and betrays itself on the right side."""
    resolved = resolve_source(source, env).rstrip("/") or "/"
    if is_socket_or_parent(resolved):
        return True
    if SOCK_FILE_RE.search(resolved):
        return True
    if SOCK_VAR_RE.search(source):
        return True
    target = (target or "").rstrip("/")
    if SOCK_FILE_RE.search(target) or target in DOCKER_SOCKETS:
        return True
    return False


def is_socket_file_bind(source: str, env: dict) -> bool:
    """True only if the resolved source is a socket FILE - never a parent
    directory of one and never a procfs alias of the host root: the proxy
    exception must not cover /run, /proc/<pid>/root/... & friends."""
    resolved = resolve_source(source, env).rstrip("/") or "/"
    if re.match(r"/proc/\d+/root(/|$)", resolved):
        return False
    return bool(SOCK_FILE_RE.search(resolved)) or resolved in DOCKER_SOCKETS


def normalized_volumes(service) -> list[dict]:
    """Volumes as dicts with source/target/read_only keys (short or long syntax)."""
    volumes = []
    for volume in service.get("volumes") or []:
        if isinstance(volume, str):
            parts = volume.split(":")
            entry = {"source": parts[0], "target": parts[1] if len(parts) > 1 else parts[0]}
            entry["read_only"] = len(parts) > 2 and "ro" in parts[2].split(",")
            # Bind sources are absolute paths, relative paths, ~ or env vars;
            # a bare name is a named volume.
            entry["type"] = (
                "bind"
                if entry["source"][:1] in ("/", ".", "~", "$")
                else "volume"
            )
        else:
            entry = {
                "type": volume.get("type", "bind"),
                "source": volume.get("source", ""),
                "target": volume.get("target", ""),
                "read_only": bool(volume.get("read_only")),
            }
        volumes.append(entry)
    return volumes


def is_socket_or_parent(source: str) -> bool:
    """True if `source` is a Docker socket (or the /var/run alias) or one of
    their parent directories (the socket would be reachable as
    <source>/docker.sock)."""
    source = source.rstrip("/") or "/"
    for socket in DOCKER_SOCKETS:
        if source == socket or socket.startswith(source + "/"):
            return True
    return False


def test_no_service_mounts_docker_socket_or_its_parent_directories():
    problems = []
    for compose_file, service_name, service in load_services():
        env = load_env_example(compose_file.parent)
        for volume in normalized_volumes(service):
            if volume["type"] != "bind":
                continue
            if volume["source"] and is_socket_bind(volume["source"], volume["target"], env):
                if (
                    SOCKET_PROXY_IMAGE_RE.search(str(service.get("image") or ""))
                    and volume["read_only"]
                    and is_socket_file_bind(volume["source"], env)
                ):
                    # Sanctioned exception (module docstring): the filtering
                    # proxy of the monitor-only Watchtower stack, socket file
                    # read-only.
                    continue
                problems.append(
                    f"{compose_file}: service '{service_name}' mounts "
                    f"'{volume['source']}' (Docker socket, a parent directory of it, "
                    "or an unverifiable socket bind)"
                )
    assert not problems, "\n".join(problems)


def test_root_filesystem_mounts_mask_the_docker_socket():
    """A read-only mount of the host root also exposes /run and with it the
    Docker socket. Every such mount must be followed by a tmpfs mount that
    masks <target>/run."""
    problems = []
    for compose_file, service_name, service in load_services():
        volumes = normalized_volumes(service)
        for volume in volumes:
            source = volume["source"].rstrip("/") or "/"
            # /proc/<pid>/root exposes the host root filesystem just like /.
            is_root = source == "/" or bool(PROC_ROOT_RE.match(source))
            if volume["type"] == "bind" and is_root:
                mask_target = volume["target"].rstrip("/") + "/run"
                masked = any(
                    v["type"] == "tmpfs" and v["target"].rstrip("/") == mask_target
                    for v in volumes
                )
                if not masked:
                    problems.append(
                        f"{compose_file}: service '{service_name}' mounts the host "
                        f"root at '{volume['target']}' without a tmpfs mask over "
                        f"'{mask_target}' (Docker socket reachable)"
                    )
    assert not problems, "\n".join(problems)


def test_no_service_installs_packages_at_container_start():
    problems = []
    for compose_file, service_name, service in load_services():
        for field in ("entrypoint", "command", "healthcheck"):
            value = service.get(field)
            if value is None:
                continue
            if field == "healthcheck":
                value = (value or {}).get("test")
                if value is None:
                    continue
            if not isinstance(value, list):
                value = [value]
            for part in value:
                if PACKAGE_INSTALL_RE.search(str(part)):
                    problems.append(
                        f"{compose_file}: service '{service_name}' installs "
                        f"packages at start ({field}: {part!r})"
                    )
    assert not problems, "\n".join(problems)


def test_certbot_services_have_no_daemon_access_and_no_expiry_healthcheck():
    compose = REPO_ROOT / "proxy" / "docker-compose.proxy.yml"
    doc = yaml.safe_load(compose.read_text()) or {}
    services = doc.get("services") or {}
    assert "certbot-renew" not in services, (
        "renewal must run on the host systemd timer (proxy/systemd/), "
        "not in a container"
    )
    certbot = services.get("certbot")
    assert certbot, "one-shot certbot service is missing"
    for volume in normalized_volumes(certbot):
        assert not is_socket_or_parent(str(volume["source"])), (
            f"certbot mounts '{volume['source']}' - the Docker API grants host root"
        )
    healthcheck = certbot.get("healthcheck") or {}
    test_cmd = healthcheck.get("test") or []
    assert not any("certificates" in str(t) for t in test_cmd), (
        "renewal/expiry state must be verified by the host timer, "
        "not by a `certbot certificates` healthcheck"
    )


def test_renewal_timer_and_script_are_shipped():
    script = REPO_ROOT / "proxy" / "scripts" / "renew-certificates.sh"
    assert script.is_file() and script.stat().st_mode & 0o111, "renewal script missing/not executable"
    service = (REPO_ROOT / "proxy" / "systemd" / "certbot-renew.service").read_text()
    timer = (REPO_ROOT / "proxy" / "systemd" / "certbot-renew.timer").read_text()
    assert "renew-certificates.sh" in service
    assert "Persistent=true" in timer, "timer must catch up after host downtime"
    assert "OnCalendar=*-*-* 03:00:00" in timer, (
        "certificates expire after 90 days - the timer cadence is the safety "
        "property (daily at 03:00); changing it requires updating this test"
    )
    assert "Unit=certbot-renew.service" in timer, "timer must run the renewal service"
    assert "Requisite=docker.service" in service and "Requires=docker.service" not in service, (
        "scheduled renewal must fail loudly when Docker was deliberately stopped, "
        "not start the daemon (and every restart-policy container) on its own"
    )
    assert "RandomizedDelaySec" in timer, "timer must spread load (Let's Encrypt)"
    script_text = script.read_text()
    assert "renew" in script_text
    assert "docker.sock" not in script_text + service + timer


def test_certbot_data_mount_modes():
    """ACME account data and private keys are writable only where required:
    certbot must write them, nginx must retain read-only access."""
    doc = yaml.safe_load((REPO_ROOT / "proxy" / "docker-compose.proxy.yml").read_text())
    services = doc["services"]

    def letsencrypt_volumes(service):
        return [v for v in normalized_volumes(service) if v["target"].rstrip("/") == "/etc/letsencrypt"]

    nginx_mounts = letsencrypt_volumes(services["nginx"])
    assert nginx_mounts, "nginx must mount the certificates (/etc/letsencrypt)"
    assert all(v["read_only"] for v in nginx_mounts), "nginx must mount /etc/letsencrypt read-only"

    certbot_mounts = letsencrypt_volumes(services["certbot"])
    assert certbot_mounts, "certbot must mount its data directory (/etc/letsencrypt)"
    assert all(not v["read_only"] for v in certbot_mounts), (
        "certbot must keep write access to /etc/letsencrypt (renewal writes)"
    )


def test_policy_helpers_reject_canonical_socket_aliases():
    """Self-tests for the policy helpers (negative cases)."""
    for source in (
        "/run",
        "/run/",
        "/run/docker.sock",
        "/var/run",
        "/var/run/docker.sock",
        "/var",
        "/var/",
    ):
        assert is_socket_or_parent(source), source
    for source in ("/var/lib/docker", "/proc", "/sys", "/dev/disk", "/home/user"):
        assert not is_socket_or_parent(source), source
    # The same guarantees must hold through env indirection, non-canonical
    # paths and procfs aliases (proven bypasses of the old literal check).
    env = {"DOCKER_SOCK": "/run/docker.sock", "DATA_DIR": "/srv/data"}
    assert is_socket_bind("${DOCKER_SOCK}", "/var/run/docker.sock", env), "copy-paste idiom"
    assert is_socket_bind("/run/docker/docker.sock", "/var/run/docker.sock", {}), "non-canonical path"
    assert is_socket_bind("/proc/1/root/run/docker.sock", "/var/run/docker.sock", {}), "procfs alias"
    assert is_socket_bind("${DATA_DIR}", "/var/run/docker.sock", {}), "unresolvable SOCK-named variable"
    assert not is_socket_bind("${DATA_DIR}/config", "/config", env), "legit data bind"
    assert not is_socket_bind("/srv/data", "/srv/data", {}), "plain bind"
    assert PROC_ROOT_RE.match("/proc/1/root") and PROC_ROOT_RE.match("/proc/23/root/")
    assert not PROC_ROOT_RE.match("/proc") and not PROC_ROOT_RE.match("/proc/1/rootrun")
    # The proxy exception is narrower than the ban: socket FILE binds only -
    # parent directories and procfs aliases are never excepted.
    env = {"DATA_DIR": "/srv/data", "DOCKER_SOCK": "/run/docker.sock"}
    assert is_socket_file_bind("/var/run/docker.sock", env)
    assert is_socket_file_bind("${DOCKER_SOCK}", env), "resolves to a socket file"
    assert is_socket_file_bind("/run/docker/docker.sock", env), "non-canonical path"
    assert not is_socket_file_bind("/var/run", env), "parent directory"
    assert not is_socket_file_bind("/run", env), "parent directory"
    assert not is_socket_file_bind("/proc/1/root", env), "bare procfs root"
    assert not is_socket_file_bind("/proc/1/root/run/docker.sock", env), "procfs alias"
    assert not is_socket_file_bind("${DATA_DIR}", env), "plain data bind"
    assert not is_socket_file_bind("${UNSET_VAR}", env), "unresolved variable"


def test_package_install_regex_matches_common_forms():
    for command in (
        "apk add docker-cli",
        "apk --no-cache add docker-cli",
        "apt-get update && apt-get install -y curl",
        "apt-get -y install curl",
        "pip install requests",
        "npm install -g something",
    ):
        assert PACKAGE_INSTALL_RE.search(command), command
    for command in (
        "nginx -g 'daemon off;'",
        "apk list --installed",
        "docker compose up -d",
    ):
        assert not PACKAGE_INSTALL_RE.search(command), command
