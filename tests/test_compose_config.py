"""Layer B: every compose file must pass ``docker compose config``.

This validates the full Docker Compose schema, variable interpolation and
service definitions. The environment is assembled from the stack's
``env.example`` templates (merged across stacks, with same-file variable
references expanded), which is exactly the state a user gets after
``cp env.example .env``.

Requires only the Docker CLI - no running daemon.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from conftest import REPO_ROOT, iter_compose_files

ENV_KEY_RE = re.compile(r"^([A-Za-z_]\w*)=(.*)$")
VAR_RE = re.compile(r"\$\{(\w+)\}")

COMPOSE_FILES = iter_compose_files(REPO_ROOT)


def load_env_examples(repo_root: Path) -> dict[str, str]:
    """Merge all stack env.example templates into one environment dict,
    expanding ``${VAR}`` references between them (e.g. jitsi's
    ``CONFIG_DIR=${NGINX_DATA_DIR}/config`` resolves against the proxy
    template)."""
    env: dict[str, str] = {}
    for env_example in sorted(repo_root.glob("*/env.example")):
        for line in env_example.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = ENV_KEY_RE.match(line)
            if match:
                env[match.group(1)] = match.group(2)

    def expand(value: str, seen: frozenset[str]) -> str:
        def substitute(match: re.Match) -> str:
            name = match.group(1)
            if name in env and name not in seen:
                return expand(env[name], seen | {name})
            return os.environ.get(name, match.group(0))

        return VAR_RE.sub(substitute, value)

    return {key: expand(value, frozenset({key})) for key, value in env.items()}


@pytest.mark.parametrize(
    "compose_file",
    COMPOSE_FILES,
    ids=lambda path: str(path.parent.name),
)
def test_docker_compose_config_valid(
    compose_file: Path, compose_cmd: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    stack_dir = compose_file.parent

    for key, value in load_env_examples(REPO_ROOT).items():
        monkeypatch.setenv(key, value)

    # Stacks reference ``env_file: .env``; provide the template so that
    # ``docker compose config`` can resolve it. Never touch an existing .env.
    env_path = stack_dir / ".env"
    created_env = not env_path.exists()
    if created_env:
        env_path.write_text((stack_dir / "env.example").read_text())

    try:
        result = subprocess.run(
            compose_cmd + ["-f", compose_file.name, "config", "-q"],
            cwd=stack_dir,
            capture_output=True,
            text=True,
        )
    finally:
        if created_env:
            env_path.unlink()

    assert result.returncode == 0, (
        f"docker compose config failed for {compose_file}:\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
