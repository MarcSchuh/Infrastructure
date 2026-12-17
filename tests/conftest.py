"""Shared fixtures for the Infrastructure test suite.

The suite has three layers:

* Layer A - pure Python static checks (no Docker required)
* Layer B - ``docker compose config`` validation (Docker CLI required,
  but no running daemon)
* Layer C - config validation inside official tool containers
  (requires a running Docker daemon)
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

# Files that Docker Compose itself merges/ignores (see .gitignore).
COMPOSE_IGNORED = ("docker-compose.override.yml",)


def iter_compose_files(repo_root: Path) -> list[Path]:
    """All stack compose files, excluding override/local files."""
    files = []
    for path in sorted(repo_root.glob("*/docker-compose*.yml")):
        if path.name in COMPOSE_IGNORED or path.name.endswith(".local.yml"):
            continue
        files.append(path)
    return files


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def compose_files(repo_root: Path) -> list[Path]:
    files = iter_compose_files(repo_root)
    assert files, "no docker-compose*.yml files found"
    return files


@pytest.fixture(scope="session")
def compose_cmd() -> list[str]:
    """Command prefix for Docker Compose (CLI only, no daemon needed)."""
    docker = shutil.which("docker")
    if docker:
        result = run([docker, "compose", "version"])
        if result.returncode == 0:
            return [docker, "compose"]
    standalone = shutil.which("docker-compose")
    if standalone:
        result = run([standalone, "version"])
        if result.returncode == 0:
            return [standalone]
    pytest.skip("docker compose is not available")


@pytest.fixture(scope="session")
def docker_cmd() -> str:
    """Path to the docker binary with a reachable daemon."""
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("docker is not available")
    result = run([docker, "version", "--format", "{{.Server.Version}}"])
    if result.returncode != 0:
        pytest.skip("docker daemon is not reachable")
    return docker
