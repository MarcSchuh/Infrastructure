"""Layer B: every compose file must pass ``docker compose config``.

Each stack is validated in the state the documented setup produces:

* the environment is built **only** from the stack's own ``env.example``
  (i.e. what a user gets from ``cp env.example .env``), plus the env files
  the README documents as prerequisites for that stack (jitsi requires
  ``source ./proxy/.env`` first - see README, "Jitsi and Reverse Proxy
  Setup"). Merging *all* stacks' templates here would mask gaps in
  individual templates, because process environment variables take
  precedence over the ``.env`` file during compose interpolation.
* values are expanded the way ``source`` expands them (files sourced in
  order, later definitions win, undefined references become empty).
* the environment is passed explicitly to the compose process so ambient
  shell variables cannot mask missing entries in the templates.
* besides the exit code, the test fails on any "variable is not set"
  warning, so a missing template entry cannot slip through as a silently
  empty value.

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
UNSET_VAR_WARNING_RE = re.compile(r'The "[^"]+" variable is not set')

COMPOSE_FILES = iter_compose_files(REPO_ROOT)

# Stacks whose documented setup requires another stack's env file to be
# sourced first (README: "source ./proxy/.env" and "source ./jitsi/.env"
# before deploying jitsi).
STACK_ENV_DEPENDENCIES: dict[str, list[str]] = {
    "jitsi": ["proxy"],
}


def parse_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = ENV_KEY_RE.match(line)
        if match:
            env[match.group(1)] = match.group(2)
    return env


def build_stack_environment(stack_dir: Path) -> dict[str, str]:
    """Environment in the state the documented setup produces: dependency
    env files sourced first, then the stack's own template (later
    definitions win). ``${VAR}`` references expand like ``source`` does;
    references that no sourced file defines expand to an empty string."""
    env: dict[str, str] = {}
    for stack in STACK_ENV_DEPENDENCIES.get(stack_dir.name, []) + [stack_dir.name]:
        env.update(parse_env_file(REPO_ROOT / stack / "env.example"))

    def expand(value: str, seen: frozenset[str]) -> str:
        def substitute(match: re.Match) -> str:
            name = match.group(1)
            if name in env and name not in seen:
                return expand(env[name], seen | {name})
            return ""

        return VAR_RE.sub(substitute, value)

    return {key: expand(value, frozenset({key})) for key, value in env.items()}


@pytest.mark.parametrize(
    "compose_file",
    COMPOSE_FILES,
    ids=lambda path: str(path.parent.name),
)
def test_docker_compose_config_valid(compose_file: Path, compose_cmd: list[str]) -> None:
    stack_dir = compose_file.parent

    # Explicit, controlled environment: only the documented stack variables
    # (plus minimal process basics) reach compose, nothing ambient.
    process_env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        **build_stack_environment(stack_dir),
    }

    # Stacks reference ``env_file: .env``; provide the template so that
    # ``docker compose config`` can resolve it. Never touch an existing .env.
    env_path = stack_dir / ".env"
    created_env = not env_path.exists()
    if created_env:
        env_path.write_text((stack_dir / "env.example").read_text())

    try:
        result = subprocess.run(
            compose_cmd + ["-f", compose_file.name, "config"],
            cwd=stack_dir,
            env=process_env,
            capture_output=True,
            text=True,
        )
    finally:
        if created_env:
            env_path.unlink()

    problems = []
    if result.returncode != 0:
        problems.append(
            f"docker compose config failed for {compose_file}:\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
    for warning in UNSET_VAR_WARNING_RE.findall(result.stderr):
        problems.append(
            f"{compose_file}: {warning} - add it to {stack_dir / 'env.example'} "
            f"or provide a default in the compose file"
        )
    assert not problems, "\n".join(problems)
