"""Layer A: structural sanity checks for all compose files."""

from __future__ import annotations

import yaml

DOCKER_SOCK = "docker.sock"


def load_services(path):
    doc = yaml.safe_load(path.read_text())
    return doc.get("services") or {}


def test_every_service_defines_image_or_build(compose_files):
    problems = []
    for compose_file in compose_files:
        for service_name, service in load_services(compose_file).items():
            if "image" not in service and "build" not in service:
                problems.append(
                    f"{compose_file}: service '{service_name}' has neither image nor build"
                )
    assert not problems, "\n".join(problems)


def test_docker_socket_mounts_are_read_only(compose_files):
    """The Docker socket grants full control over the host's Docker daemon.
    Any mount of it must at least be read-only."""
    problems = []
    for compose_file in compose_files:
        for service_name, service in load_services(compose_file).items():
            for volume in service.get("volumes") or []:
                source = str(volume).split(":")[0]
                if DOCKER_SOCK in source and not str(volume).endswith(":ro"):
                    problems.append(
                        f"{compose_file}: service '{service_name}' mounts "
                        f"'{volume}' without ':ro'"
                    )
    assert not problems, "\n".join(problems)


def test_healthchecks_have_test_command(compose_files):
    problems = []
    for compose_file in compose_files:
        for service_name, service in load_services(compose_file).items():
            healthcheck = service.get("healthcheck")
            if healthcheck is None:
                continue
            test = healthcheck.get("test")
            if not test:
                problems.append(
                    f"{compose_file}: service '{service_name}' has a healthcheck "
                    "without a test command"
                )
    assert not problems, "\n".join(problems)
