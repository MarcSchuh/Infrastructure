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
            "prom/prometheus:latest",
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
            "grafana/loki:latest",
            "-verify-config",
            "-config.file=/etc/loki/loki-config.yml",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"loki -verify-config failed:\n{result.stdout}\n{result.stderr}"
    )
