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


def test_healthchecks_do_not_discard_metrics_response_body(compose_files):
    """Healthchecks against /metrics must read the FULL response body.

    ``wget --spider`` reads the headers, then closes without reading the
    body. Against a metrics endpoint the exporter is still writing the
    body when the healthcheck closes: the unread receive queue turns the
    close into an RST and every remaining metric-family write fails with
    "connection reset by peer" - observed live on 2026-12-20 as ~294
    error lines per 30s probe on node_exporter (~850k lines/day into
    Loki). Read the body to /dev/null instead; --spider stays fine on
    tiny-body endpoints.
    """
    problems = []
    for compose_file in compose_files:
        for service_name, service in load_services(compose_file).items():
            healthcheck = service.get("healthcheck") or {}
            command = healthcheck.get("test")
            parts = [command] if isinstance(command, str) else (command or [])
            joined = " ".join(str(p) for p in parts)
            if "--spider" in joined and "/metrics" in joined:
                problems.append(
                    f"{compose_file}: service '{service_name}': healthcheck "
                    "uses --spider against /metrics - the body is discarded "
                    "mid-write, flooding the exporter log with "
                    "connection-reset errors (live incident 2026-12-20); "
                    "read the full body instead (wget -q -O /dev/null)"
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
