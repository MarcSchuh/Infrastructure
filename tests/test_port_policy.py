"""Layer A: external port exposure policy for issue #26.

Docker publishes container ports below UFW INPUT, so UFW alone does not
restrict them. docs/port-matrix.yml is the authoritative external port list;
this test keeps it in sync with the compose publications, the DOCKER-USER
firewall allowlist and the README firewall section (planned ports not
published, internal-only ports never published)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from conftest import REPO_ROOT, iter_compose_files

MATRIX = REPO_ROOT / "docs" / "port-matrix.yml"
FIREWALL_SCRIPT = REPO_ROOT / "firewall" / "docker-firewall.sh"
FIREWALL_UNIT = REPO_ROOT / "firewall" / "docker-firewall.service"
FIREWALL_ENV_EXAMPLE = REPO_ROOT / "firewall" / "env.example"
README = REPO_ROOT / "README.md"


def load_matrix() -> dict:
    return yaml.safe_load(MATRIX.read_text())


def load_env_example(stack_dir: Path) -> dict[str, str]:
    env_file = stack_dir / "env.example"
    values: dict[str, str] = {}
    if not env_file.exists():
        return values
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def resolve_port_value(spec: str, env: dict[str, str], context: str) -> int:
    match = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}", spec)
    if match:
        var, default = match.group(1), match.group(2)
        value = env.get(var, default)
        if value is None:
            raise AssertionError(f"{context}: {var} has neither env.example value nor default")
        spec = value
    if not spec.isdigit():
        raise AssertionError(f"{context}: cannot resolve port specification {spec!r}")
    return int(spec)


def split_port_fields(text: str) -> list[str]:
    """Split a short-syntax port spec on ':' outside ${...} expressions."""
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    index = 0
    while index < len(text):
        if text.startswith("${", index):
            depth += 1
            current.append("${")
            index += 2
            continue
        char = text[index]
        if char == "}" and depth:
            depth -= 1
            current.append(char)
        elif char == ":" and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
        index += 1
    parts.append("".join(current))
    return parts


def parse_port_entry(entry, env: dict[str, str], context: str) -> tuple[int, str, int, str]:
    """Return (host_port, protocol, container_port, host_bind) for a compose
    ports entry. host_bind is the explicit bind address or 0.0.0.0 when the
    publication omits one (Docker's all-interfaces default)."""
    if isinstance(entry, dict):
        host = entry.get("published")
        target = entry.get("target")
        proto = entry.get("protocol", "tcp")
        if host is None or target is None:
            raise AssertionError(f"{context}: published/random container port: {entry!r}")
        return (
            resolve_port_value(str(host), env, context),
            str(proto),
            resolve_port_value(str(target), env, context),
            str(entry.get("host_ip") or "0.0.0.0"),
        )
    text = str(entry)
    proto = "tcp"
    if "/" in text:
        text, proto = text.rsplit("/", 1)
    parts = split_port_fields(text)
    if len(parts) < 2:
        raise AssertionError(
            f"{context}: container port published on a random host port: {entry!r}"
        )
    bind = parts[0] if len(parts) >= 3 else "0.0.0.0"
    host_spec, container_spec = parts[-2], parts[-1]
    return (
        resolve_port_value(host_spec, env, context),
        proto,
        resolve_port_value(container_spec, env, context),
        bind,
    )


LOOPBACK_BINDS = ("127.0.0.1", "::1")


def is_loopback_bind(bind: str) -> bool:
    return bind in LOOPBACK_BINDS


def published_ports() -> dict[tuple[int, str], dict]:
    """All published compose ports: (host_port, protocol) -> details."""
    published: dict[tuple[int, str], dict] = {}
    for compose_file in iter_compose_files(REPO_ROOT):
        stack_dir = compose_file.parent
        env = load_env_example(stack_dir)
        doc = yaml.safe_load(compose_file.read_text()) or {}
        for service_name, service in (doc.get("services") or {}).items():
            for entry in service.get("ports") or []:
                context = f"{compose_file.relative_to(REPO_ROOT)}:{service_name}"
                host, proto, container, bind = parse_port_entry(entry, env, context)
                key = (host, proto)
                assert key not in published, (
                    f"{context}: port {host}/{proto} published twice "
                    f"(also in {published[key]['service']})"
                )
                published[key] = {
                    "stack": stack_dir.name,
                    "service": service_name,
                    "container_port": container,
                    "bind": bind,
                }
    return published


def matrix_entries(status: str | None = None, enforcement: str | None = None):
    for entry in load_matrix().get("ports") or []:
        if status is not None and entry.get("status") != status:
            continue
        if enforcement is not None and entry.get("enforcement") != enforcement:
            continue
        yield entry


def test_matrix_schema_and_planned_decisions():
    matrix = load_matrix()
    entries = list(matrix.get("ports") or [])
    assert entries, "port matrix is empty"
    seen = set()
    for entry in entries:
        context = f"port matrix entry {entry.get('port')}/{entry.get('protocol')}"
        for field in ("port", "protocol", "bind", "purpose", "owner", "enforcement", "status"):
            assert entry.get(field), f"{context}: missing {field}"
        assert isinstance(entry["port"], int) and 1 <= entry["port"] <= 65535
        assert entry["protocol"] in ("tcp", "udp"), context
        assert entry["enforcement"] in ("ufw", "docker-user", "loopback"), context
        assert entry["status"] in ("approved", "planned"), context
        assert isinstance(entry["bind"], list) and entry["bind"], context
        if entry["enforcement"] == "loopback":
            assert set(entry["bind"]) <= {"127.0.0.1", "::1"}, (
                f"{context}: loopback entries must only bind loopback addresses"
            )
            assert entry.get("stack") and entry.get("container_port"), (
                f"{context}: loopback entries need stack and container_port"
            )
        else:
            assert not any(is_loopback_bind(b) for b in entry["bind"]), (
                f"{context}: WAN entries must not bind loopback addresses"
            )
        key = (entry["port"], entry["protocol"])
        assert key not in seen, f"{context}: duplicate entry"
        seen.add(key)

    decisions = " ".join(
        f"{d.get('service', '')} {d.get('decision', '')}"
        for d in matrix.get("decisions") or []
    ).lower()
    assert "forgejo" in decisions, "planned Forgejo SSH decision missing from port matrix"
    assert "hermes" in decisions, "planned Hermes UI decision missing from port matrix"
    assert "ipv6" in decisions, "IPv6 enforcement decision missing from port matrix"
    assert "watchtower" in decisions, "Watchtower port decision missing from port matrix"
    assert any(e.get("status") == "planned" for e in entries), (
        "planned Forgejo SSH port must be listed as 'planned'"
    )


def test_published_compose_ports_match_approved_matrix_entries():
    all_published = published_ports()
    published = {
        key: details
        for key, details in all_published.items()
        if not is_loopback_bind(details["bind"])
    }
    approved = {
        (e["port"], e["protocol"]): e
        for e in matrix_entries(status="approved", enforcement="docker-user")
    }
    unlisted = sorted(set(published) - set(approved))
    missing = sorted(set(approved) - set(published))
    assert not unlisted, f"published but not approved in docs/port-matrix.yml: {unlisted}"
    assert not missing, f"approved in docs/port-matrix.yml but not published: {missing}"
    for key, details in published.items():
        entry = approved[key]
        assert entry.get("stack") == details["stack"], (
            f"{key}: matrix says stack {entry.get('stack')!r}, compose says {details['stack']!r}"
        )
        assert entry.get("container_port") == details["container_port"], (
            f"{key}: matrix container_port {entry.get('container_port')} != "
            f"compose {details['container_port']}"
        )


def test_loopback_publications_match_matrix_and_stay_off_wan():
    """Loopback-published ports (Loki 3100 for the host-side Docker loki
    logging driver, #82) are declared explicitly, bound to loopback only and
    never part of the UFW/DOCKER-USER WAN allowlists."""
    all_published = published_ports()
    published_loopback = {
        key: details
        for key, details in all_published.items()
        if is_loopback_bind(details["bind"])
    }
    declared_loopback = {
        (e["port"], e["protocol"]): e
        for e in matrix_entries(enforcement="loopback")
    }
    assert published_loopback, "expected at least Loki's loopback publication"
    assert set(published_loopback) == set(declared_loopback), (
        f"loopback publication drift: published={sorted(published_loopback)} "
        f"declared={sorted(declared_loopback)}"
    )
    for key, details in published_loopback.items():
        entry = declared_loopback[key]
        assert entry.get("stack") == details["stack"], key
        assert entry.get("container_port") == details["container_port"], key
        assert entry["bind"] and all(is_loopback_bind(b) for b in entry["bind"]), key

    script = FIREWALL_SCRIPT.read_text()
    tcp_match = re.search(r'^ALLOWED_TCP_PORTS="([^"]*)"', script, re.M)
    udp_match = re.search(r'^ALLOWED_UDP_PORTS="([^"]*)"', script, re.M)
    assert tcp_match and udp_match
    allowlisted_tcp = {int(p) for p in tcp_match.group(1).split()}
    allowlisted_udp = {int(p) for p in udp_match.group(1).split()}
    readme = README.read_text()
    ufw_ports = {
        (int(port), proto)
        for port, proto in re.findall(r"sudo ufw allow (\d+)/(tcp|udp)", readme)
    }
    for port, proto in declared_loopback:
        if proto == "tcp":
            assert port not in allowlisted_tcp, f"loopback port {port}/tcp in WAN allowlist"
        else:
            assert port not in allowlisted_udp, f"loopback port {port}/udp in WAN allowlist"
        assert (port, proto) not in ufw_ports, f"loopback port {port}/{proto} in README UFW list"


def test_planned_ports_are_not_published():
    published = published_ports()
    for entry in matrix_entries(status="planned"):
        key = (entry["port"], entry["protocol"])
        assert key not in published, (
            f"planned port {key[0]}/{key[1]} is already published by {published[key]}"
        )


def test_internal_only_ports_are_never_published():
    published = published_ports()
    for entry in load_matrix().get("internal_only") or []:
        stack = entry["service"].split("/", 1)[0]
        for spec in entry["ports"]:
            port, proto = spec.split("/", 1)
            port_key = (int(port), proto)
            owner = published.get(port_key)
            if owner and owner["stack"] == stack:
                # Only an explicit loopback publication declared in the
                # matrix (Loki 3100 for the host-side loki driver) is allowed.
                loopback_declared = any(
                    (e["port"], e["protocol"]) == port_key
                    for e in matrix_entries(enforcement="loopback")
                )
                assert is_loopback_bind(owner["bind"]) and loopback_declared, (
                    f"{entry['service']}: internal port {spec} must not be published "
                    f"on a WAN address (found in {owner and owner['service']})"
                )


def test_jitsi_web_and_prosody_have_no_published_ports():
    doc = yaml.safe_load((REPO_ROOT / "jitsi" / "docker-compose.jitsi.yml").read_text())
    services = doc["services"]
    for name in ("prosody", "jicofo", "web"):
        assert not services[name].get("ports"), (
            f"jitsi/{name}: must stay internal (reached via nginx or jitsi_network)"
        )
    assert services["jvb"].get("ports") == ["10000:10000/udp"], (
        "jitsi/jvb: 10000/udp is the required external media port"
    )
    jitsi_conf = (REPO_ROOT / "proxy" / "jitsi.conf").read_text()
    assert "set $upstream_web web;" in jitsi_conf
    assert "proxy_pass http://$upstream_web:80;" in jitsi_conf, (
        "proxy/jitsi.conf must reach Jitsi web over jitsi_network "
        "via a dynamically resolved upstream"
    )


def test_firewall_allowlist_matches_matrix():
    script = FIREWALL_SCRIPT.read_text()
    assert script.startswith("#!/bin/sh")
    tcp_match = re.search(r'^ALLOWED_TCP_PORTS="([^"]*)"', script, re.M)
    udp_match = re.search(r'^ALLOWED_UDP_PORTS="([^"]*)"', script, re.M)
    assert tcp_match and udp_match, "firewall allowlists not found in script"
    script_tcp = {int(p) for p in tcp_match.group(1).split()}
    script_udp = {int(p) for p in udp_match.group(1).split()}

    approved = list(matrix_entries(status="approved", enforcement="docker-user"))
    matrix_tcp = {e["port"] for e in approved if e["protocol"] == "tcp"}
    matrix_udp = {e["port"] for e in approved if e["protocol"] == "udp"}
    assert script_tcp == matrix_tcp, f"TCP allowlist drift: {script_tcp} != {matrix_tcp}"
    assert script_udp == matrix_udp, f"UDP allowlist drift: {script_udp} != {matrix_udp}"

    # Both address families must be filtered and traffic must be restricted to
    # the WAN interface only (bridge traffic must stay untouched).
    assert "apply_family iptables" in script
    assert "apply_family ip6tables" in script
    # Allow rules must match the external (pre-DNAT) host port, not the
    # post-DNAT container port, so non-1:1 publications stay covered.
    rule_lines = [
        line for line in script.splitlines() if "-A DOCKER-USER" in line or "-I DOCKER-USER" in line
    ]
    assert any("--ctorigdstport" in line for line in rule_lines)
    assert not any("--dport" in line for line in rule_lines)
    # Fail-closed ordering: the scoped DROP is appended immediately after the
    # flush, before any allow rule is inserted.
    lines = script.splitlines()
    flush_idx = next(i for i, l in enumerate(lines) if "-F DOCKER-USER" in l)
    drop_idx = next(i for i, l in enumerate(lines) if "-j DROP" in l)
    first_insert_idx = next((i for i, l in enumerate(lines) if "-I DOCKER-USER" in l), len(lines))
    assert flush_idx < drop_idx < first_insert_idx, (
        "the DROP rule must be appended right after the flush (fail-closed), "
        "allow rules are inserted above it"
    )
    drop_rules = [line for line in rule_lines if "-j DROP" in line]
    assert drop_rules, "firewall script has no default drop rule"
    for line in drop_rules:
        assert "-i " in line, f"unconditional drop would break inter-container traffic: {line}"

    unit = FIREWALL_UNIT.read_text()
    assert "docker-firewall.sh" in unit
    assert "After=docker.service" in unit
    assert "PartOf=docker.service" in unit, (
        "unit must be reapplied when docker.service is restarted"
    )
    assert "EnvironmentFile=/etc/default/docker-firewall" in unit
    assert "WantedBy=multi-user.target" in unit
    assert "WAN_INTERFACE=" in FIREWALL_ENV_EXAMPLE.read_text()


def test_host_networked_services_are_declared_in_the_matrix():
    """network_mode: host bypasses port publishing (and the DOCKER-USER
    policy): such services listen directly on host ports. They must be
    declared in the matrix so the exposure model stays authoritative."""
    declared = {e["service"] for e in load_matrix().get("host_networked") or []}
    problems = []
    for compose_file in iter_compose_files(REPO_ROOT):
        doc = yaml.safe_load(compose_file.read_text()) or {}
        for service_name, service in (doc.get("services") or {}).items():
            if service.get("network_mode") == "host":
                key = f"{compose_file.parent.name}/{service_name}"
                if key not in declared:
                    problems.append(
                        f"{compose_file}: service '{service_name}' uses network_mode: host "
                        "without an entry in docs/port-matrix.yml (host_networked)"
                    )
    assert not problems, "\n".join(problems)
    # And no stale matrix entries for services that no longer exist.
    used = set()
    for compose_file in iter_compose_files(REPO_ROOT):
        doc = yaml.safe_load(compose_file.read_text()) or {}
        for service_name, service in (doc.get("services") or {}).items():
            if service.get("network_mode") == "host":
                used.add(f"{compose_file.parent.name}/{service_name}")
    assert declared == used, f"host_networked drift: {declared} != {used}"


def test_readme_documents_docker_ufw_bypass_and_all_approved_ports():
    readme = README.read_text()
    assert "docs/port-matrix.yml" in readme
    assert "DOCKER-USER" in readme
    assert "firewall/docker-firewall.sh" in readme
    assert "firewall/docker-firewall.service" in readme
    assert "below UFW" in readme, (
        "README must state that Docker publishes container ports below UFW INPUT"
    )

    documented = {
        (int(port), proto)
        for port, proto in re.findall(r"sudo ufw allow (\d+)/(tcp|udp)", readme)
    }
    approved = {
        (e["port"], e["protocol"])
        for e in matrix_entries(status="approved")
        if e["enforcement"] in ("ufw", "docker-user")
    }
    assert documented == approved, (
        "README UFW allowlist must cover exactly the approved external ports: "
        f"documented={sorted(documented)} approved={sorted(approved)}"
    )


def test_readme_documents_ipv6_proxy_path_and_docker_prerequisite():
    readme = README.read_text()
    # IPv6 published traffic takes the host docker-proxy -> INPUT path with
    # IPv4-only bridges (enforced by UFW); the ip6tables DOCKER-USER policy
    # takes over once the networks are IPv6-enabled.
    assert "docker-proxy" in readme
    assert "IPV6=yes" in readme
    assert "IPv6-enabled" in readme
    # The DOCKER-USER service needs a running Docker daemon (Docker Setup is
    # documented later in the README).
    assert "only after completing the Docker Setup" in readme
