"""Layer C: validate the monitoring stack configurations with the official
tooling inside the project's own images.

* prometheus.yml via ``promtool check config``
* loki-config.yml via ``loki -verify-config``

promtail has no supported config-check entry point anymore (it is deprecated
in favour of Grafana Alloy), so it is deliberately not validated here.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

MONITORING_DIR = Path(__file__).resolve().parents[1] / "monitoring"

# Pinned by digest so a mutated or re-pushed tag cannot change what the
# tests validate (these are test tooling, not production deployments -
# see issue #28 for pinning the production images).
PROMETHEUS_IMAGE = (
    "prom/prometheus:latest@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c"
)
LOKI_IMAGE = (
    "grafana/loki:latest@sha256:4c86f2ad5003304c8da84d29da2279b04eb999d716f8089c88e4fa4a44b0781e"
)


def test_prometheus_config_valid(docker_cmd: str) -> None:
    config = MONITORING_DIR / "prometheus.yml"
    result = subprocess.run(
        [
            docker_cmd,
            "run",
            "--rm",
            "-v",
            f"{config}:/etc/prometheus/prometheus.yml:ro",
            "--entrypoint",
            "promtool",
            PROMETHEUS_IMAGE,
            "check",
            "config",
            "/etc/prometheus/prometheus.yml",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"promtool check config failed:\n{result.stdout}\n{result.stderr}"
    )


def test_loki_config_valid(docker_cmd: str) -> None:
    config = MONITORING_DIR / "loki-config.yml"
    result = subprocess.run(
        [
            docker_cmd,
            "run",
            "--rm",
            "-v",
            f"{config}:/etc/loki/loki-config.yml:ro",
            LOKI_IMAGE,
            "-verify-config",
            "-config.file=/etc/loki/loki-config.yml",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"loki -verify-config failed:\n{result.stdout}\n{result.stderr}"
    )
