"""Layer A: compose file naming and network consistency.

* Compose files must follow the ``docker-compose.<stack>.yml`` pattern where
  ``<stack>`` matches the directory name (catches typos like the former
  ``docker-compose.bonic.yml``).
* Every network referenced by a service must be declared in the file's
  top-level ``networks:`` section.
* Every declared network must actually be used (stale declarations are
  removed to keep the files honest).
"""

from __future__ import annotations

import re

import yaml

NAME_RE = re.compile(r"^docker-compose\.[a-z0-9-]+\.yml$")


def load_compose(path):
    return yaml.safe_load(path.read_text())


def test_compose_file_naming(compose_files):
    problems = []
    for compose_file in compose_files:
        if not NAME_RE.match(compose_file.name):
            problems.append(f"{compose_file.name}: unexpected file name pattern")
            continue
        stack = compose_file.name[len("docker-compose.") : -len(".yml")]
        if stack != compose_file.parent.name:
            problems.append(
                f"{compose_file}: stack suffix '{stack}' does not match "
                f"directory '{compose_file.parent.name}'"
            )
    assert not problems, "\n".join(problems)


def test_services_only_use_declared_networks(compose_files):
    problems = []
    for compose_file in compose_files:
        doc = load_compose(compose_file)
        declared = {str(name) for name in (doc.get("networks") or {})}
        for service_name, service in (doc.get("services") or {}).items():
            if "network_mode" in service:
                continue  # host/none networking cannot combine with networks
            used = service.get("networks") or {}
            if isinstance(used, list):
                used = {str(name): None for name in used}
            undeclared = {str(name) for name in used} - declared
            if undeclared:
                problems.append(
                    f"{compose_file}: service '{service_name}' uses undeclared "
                    f"network(s) {sorted(undeclared)}"
                )
    assert not problems, "\n".join(problems)


def test_no_unused_network_declarations(compose_files):
    problems = []
    for compose_file in compose_files:
        doc = load_compose(compose_file)
        declared = {str(name) for name in (doc.get("networks") or {})}
        used: set[str] = set()
        for service in (doc.get("services") or {}).values():
            if "network_mode" in service:
                continue
            service_networks = service.get("networks") or {}
            if isinstance(service_networks, list):
                used.update(str(name) for name in service_networks)
            else:
                used.update(str(name) for name in service_networks)
        unused = declared - used
        if unused:
            problems.append(f"{compose_file}: unused network declaration(s) {sorted(unused)}")
    assert not problems, "\n".join(problems)
