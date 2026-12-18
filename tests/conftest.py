"""Shared fixtures for the Infrastructure test suite.

The suite has three layers:

* Layer A - pure Python static checks (no Docker required)
* Layer B - ``docker compose config`` validation (Docker CLI required,
  but no running daemon)
* Layer C - config validation inside official tool containers
  (requires a running Docker daemon)
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

# Fail-closed mode for CI: when set (see .github/workflows/tests.yml), a
# missing Docker CLI or daemon aborts the whole session instead of silently
# skipping the Docker-dependent tests. A runner that lost its Docker must
# turn the pipeline red, never green.
REQUIRE_DOCKER = os.environ.get("INFRASTRUCTURE_TESTS_REQUIRE_DOCKER") == "1"


def require_or_skip(reason: str) -> None:
    """Locally: skip. In fail-closed mode: abort the entire session."""
    if REQUIRE_DOCKER:
        pytest.exit(
            f"FAIL-CLOSED: {reason}. INFRASTRUCTURE_TESTS_REQUIRE_DOCKER=1 "
            "is set, Docker-dependent tests must not be skipped.",
            returncode=1,
        )
    pytest.skip(reason)

# Files that Docker Compose itself merges/ignores (see .gitignore).
COMPOSE_IGNORED = ("docker-compose.override.yml",)


def iter_compose_files(repo_root: Path) -> list[Path]:
    """All stack compose files (including Docker Compose v2's default
    ``compose.yaml`` naming), excluding override/local files. Policy tests
    rely on this being exhaustive: a stack that is not discovered here is
    not checked by any Layer A policy."""
    files = []
    for pattern in ("*/docker-compose*.yml", "*/docker-compose*.yaml", "*/compose.yml", "*/compose.yaml"):
        files.extend(repo_root.glob(pattern))
    result = []
    for path in sorted(set(files)):
        if path.name in COMPOSE_IGNORED or path.name.endswith(".local.yml") or path.name.endswith(".local.yaml"):
            continue
        result.append(path)
    return result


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
    require_or_skip("docker compose is not available")


@pytest.fixture(scope="session")
def docker_cmd() -> str:
    """Path to the docker binary with a reachable daemon."""
    docker = shutil.which("docker")
    if not docker:
        require_or_skip("docker is not available")
    result = run([docker, "version", "--format", "{{.Server.Version}}"])
    if result.returncode != 0:
        require_or_skip("docker daemon is not reachable")
    return docker
