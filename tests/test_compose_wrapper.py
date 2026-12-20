"""Layer A: guards for the compose deploy wrapper (#68).

The wrapper owns the -f file set per stack: Nextcloud always needs the
gitignored *.local.yml overlay, every other stack uses only its base compose
file. A missing overlay must abort instead of silently recreating without it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import REPO_ROOT

WRAPPER = REPO_ROOT / "scripts" / "compose.sh"

FAKE_DOCKER = r"""#!/bin/sh
printf '%s\n' "$@" > "$DOCKER_ARGS_LOG"
exit 0
"""


@pytest.fixture
def fake_repo(tmp_path: Path):
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    wrapper = scripts / "compose.sh"
    shutil.copy2(WRAPPER, wrapper)

    stacks = {}
    for compose_file in sorted(REPO_ROOT.glob("*/docker-compose.*.yml")):
        if compose_file.name.endswith(".local.yml"):
            continue
        stack = compose_file.name.removeprefix("docker-compose.").removesuffix(".yml")
        target = repo / compose_file.parent.name / compose_file.name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("services: {}\n")
        stacks[stack] = target

    nextcloud_overlay = repo / "nextcloud" / "docker-compose.nextcloud.local.yml"
    nextcloud_overlay.write_text("services: {}\n")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    args_log = tmp_path / "docker-args.log"

    def run(*args, with_overlay: bool = True, extra_env=None):
        if not with_overlay:
            nextcloud_overlay.unlink(missing_ok=True)
        elif not nextcloud_overlay.exists():
            nextcloud_overlay.write_text("services: {}\n")
        if args_log.exists():
            args_log.unlink()
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
        env["DOCKER_ARGS_LOG"] = str(args_log)
        if extra_env:
            env.update(extra_env)
        result = subprocess.run(
            [str(wrapper), *args],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
        )
        called_args = args_log.read_text().splitlines() if args_log.exists() else None
        return result, called_args

    return {"run": run, "repo": repo, "stacks": stacks, "overlay": nextcloud_overlay}


def test_wrapper_exists_executable_and_syntax_ok():
    assert WRAPPER.is_file() and WRAPPER.stat().st_mode & 0o111
    assert WRAPPER.read_text().splitlines()[0] == "#!/bin/sh"
    result = subprocess.run(["sh", "-n", str(WRAPPER)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_wrapper_knows_every_compose_stack(fake_repo):
    expected = set(fake_repo["stacks"])
    assert "nextcloud" in expected and len(expected) > 1
    for stack in sorted(expected):
        result, called = fake_repo["run"](stack, "ps")
        assert result.returncode == 0, f"{stack}: {result.stderr}"
        base = fake_repo["stacks"][stack]
        if stack == "nextcloud":
            assert called == [
                "compose",
                "-f",
                str(base),
                "-f",
                str(fake_repo["overlay"]),
                "ps",
            ]
        else:
            assert called == ["compose", "-f", str(base), "ps"], stack


def test_nextcloud_without_overlay_fails_safe(fake_repo):
    result, called = fake_repo["run"]("nextcloud", "up", "-d", with_overlay=False)
    assert result.returncode != 0
    assert called is None, "docker must not be called when the overlay is missing"
    assert "overlay" in result.stderr.lower()
    assert "refusing" in result.stderr.lower()


def test_unknown_stack_and_missing_stack_are_rejected(fake_repo):
    result, called = fake_repo["run"]("does-not-exist", "up", "-d")
    assert result.returncode != 0 and called is None
    assert "unknown stack" in result.stderr
    result, called = fake_repo["run"]()
    assert result.returncode != 0 and called is None
    assert "Usage:" in result.stderr


@pytest.mark.parametrize(
    "bad_option",
    [
        ["-f", "other.yml"],
        ["--file=other.yml"],
        ["-p", "other"],
        ["--project-name", "other"],
        ["--project-directory", "/tmp"],
    ],
)
def test_caller_cannot_supply_compose_file_or_project_options(fake_repo, bad_option):
    result, called = fake_repo["run"]("nextcloud", *bad_option, "up", "-d")
    assert result.returncode != 0
    assert called is None
    assert "not allowed" in result.stderr


def test_logs_follow_flag_is_still_allowed(fake_repo):
    result, called = fake_repo["run"]("wordpress", "logs", "-f")
    assert result.returncode == 0, result.stderr
    assert called[-2:] == ["logs", "-f"]


def test_compose_file_env_cannot_inject_extra_files(fake_repo):
    result, called = fake_repo["run"](
        "wordpress", "ps", extra_env={"COMPOSE_FILE": "/tmp/evil.yml"}
    )
    assert result.returncode == 0, result.stderr
    assert called == [
        "compose",
        "-f",
        str(fake_repo["stacks"]["wordpress"]),
        "ps",
    ]


def test_readme_uses_wrapper_and_warns_about_required_overlay():
    readme = (REPO_ROOT / "README.md").read_text()
    assert "./scripts/compose.sh nextcloud up -d" in readme
    assert "docker compose -f docker-compose.nextcloud.yml up -d" not in readme
    assert "./scripts/compose.sh" in readme
    # Prominent warning: Nextcloud requires the local overlay.
    assert "[!WARNING]" in readme
    warning_blocks = readme.split("[!WARNING]")[1:]
    assert any("nextcloud" in block.lower() and "overlay" in block.lower() for block in warning_blocks)
    # No stale deployment invocations that bypass the guard.
    for stack in ("jitsi", "wordpress", "proxy", "watchtower", "jumphost", "monitoring"):
        assert f"docker compose -f docker-compose.{stack}.yml" not in readme, stack
