"""Behavioral runtime tests for the database backup scripts and the
README restore blocks.

The scripts are executed against a stubbed ``docker``/``mariadb-dump``/
``mariadb`` toolchain (no containers, no MariaDB server required), so the
failure paths are exercised as behavior and not merely as script text:

* interrupted backups (SIGINT while maintenance mode is switched on and
  while the dump runs) leave no artifact and never leave Nextcloud in
  maintenance mode,
* dumps that end prematurely (truncated output with exit code 0, or a
  failing client) are never published under a backup name,
* cleanup failures (maintenance mode, credentials file) are surfaced,
* the README restore blocks clean up the credentials file on both outcomes
  and only take Nextcloud back online after a successful restore.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

from conftest import REPO_ROOT

SCRIPTS = {
    "wordpress": REPO_ROOT / "wordpress" / "backup_db.sh",
    "nextcloud": REPO_ROOT / "nextcloud" / "backup_db.sh",
}

DOCKER_STUB = r"""\
#!/bin/sh
# Test stub for `docker exec`, controlled via DOCKER_STUB_* env vars
# (see tests/test_backup_scripts_runtime.py).
set -u
STATE="$DOCKER_STUB_STATE"
LOG="$DOCKER_STUB_LOG"
echo "docker $*" >> "$LOG"

container=
while [ $# -gt 0 ]; do
    case "$1" in
        exec|-i|-t) shift ;;
        -u) shift 2 ;;
        *) container="$1"; shift; break ;;
    esac
done

case "$container" in
    nextcloud_app)
        if [ "${DOCKER_STUB_APP_DOWN:-}" = 1 ]; then
            echo "Error response from daemon: No such container" >&2
            exit 1
        fi
        case " $* " in
            *" php occ maintenance:mode --on "*)
                if [ "${DOCKER_STUB_ENABLE_FAILS:-}" = 1 ]; then
                    echo "occ: could not enable maintenance mode" >&2
                    exit 1
                fi
                # The mode is switched on before the (possibly slow) call
                # returns, so an interruption during the call still leaves
                # the mode enabled and must be cleaned up by the script.
                : > "$STATE/maintenance"
                [ -n "${DOCKER_STUB_ENABLE_SLEEP:-}" ] && sleep "$DOCKER_STUB_ENABLE_SLEEP"
                ;;
            *" php occ maintenance:mode --off "*)
                rm -f "$STATE/maintenance"
                if [ "${DOCKER_STUB_DISABLE_FAILS:-}" = 1 ]; then
                    echo "occ: could not disable maintenance mode" >&2
                    exit 1
                fi
                ;;
            *" php occ maintenance:mode "*)
                if [ -f "$STATE/maintenance" ]; then
                    echo "maintenance mode is currently enabled"
                else
                    echo "maintenance mode is currently disabled"
                fi
                ;;
            *) echo "stub: unsupported occ call: $*" >&2; exit 64 ;;
        esac
        exit 0
        ;;
    *)
        export MYSQL_ROOT_PASSWORD="${DOCKER_STUB_DB_PASSWORD:-correct-password}"
        export MYSQL_DATABASE="${DOCKER_STUB_DB_NAME:-testdb}"
        case "${1:-}" in
            sh)
                if [ "${2:-}" = -c ]; then
                    script="$3"
                    shift 3
                else
                    # script comes from stdin: `docker exec -i <db> sh <<'EOF'`
                    script=$(cat)
                    shift 1
                fi
                # Redirect /var/tmp writes into the test state dir, both in
                # the script text and in its arguments.
                script=$(printf '%s' "$script" | sed "s|/var/tmp/|$STATE/|g")
                count=$#
                while [ "$count" -gt 0 ]; do
                    a=$1
                    shift
                    set -- "$@" "$(printf '%s' "$a" | sed "s|/var/tmp/|$STATE/|g")"
                    count=$((count - 1))
                done
                # Simulate an attacker-planted file at the credentials path
                # before the snippet runs (exclusive-creation test).
                if [ "${DOCKER_STUB_PREPLANT_CRED:-0}" = 1 ]; then
                    for a in "$@"; do
                        case "$a" in
                            */mariadb-backup.*.cnf) : > "$a" ;;
                        esac
                    done
                fi
                exec sh -c "$script" "$@"
                ;;
            rm)
                if [ "${DOCKER_STUB_RM_FAILS:-}" = 1 ]; then
                    echo "stub: rm failed" >&2
                    exit 1
                fi
                shift 2 # rm -f
                for f in "$@"; do rm -f "$STATE/$(basename "$f")"; done
                exit 0
                ;;
            *) echo "stub: unsupported: $*" >&2; exit 64 ;;
        esac
        ;;
esac
"""

MARIADB_DUMP_STUB = r"""\
#!/bin/sh
# Test stub for mariadb-dump; behavior via DOCKER_STUB_DUMP. Verifies the
# credentials file before pretending to dump.
trap 'exit 130' INT
cnf=
for a in "$@"; do
    case "$a" in
        --defaults-extra-file=*) cnf="${a#--defaults-extra-file=}" ;;
    esac
done
if [ -z "$cnf" ] || [ ! -f "$cnf" ]; then
    echo "stub: missing credentials file: $cnf" >&2
    exit 66
fi
if [ "$(stat -c %a "$cnf")" != "600" ]; then
    echo "stub: credentials file mode $(stat -c %a "$cnf"), expected 600" >&2
    exit 66
fi
if ! grep -Fxq "password=\"${MYSQL_ROOT_PASSWORD:-}\"" "$cnf"; then
    echo "stub: credentials file does not contain the expected password" >&2
    exit 66
fi
if [ -z "${MYSQL_DATABASE:-}" ]; then
    echo "stub: MYSQL_DATABASE not set" >&2
    exit 66
fi
case "${DOCKER_STUB_DUMP:-ok}" in
    ok)
        printf -- '-- MariaDB dump 11.8\n'
        printf -- 'CREATE TABLE demo (id INT);\n'
        printf -- 'INSERT INTO demo VALUES (1);\n'
        printf -- '-- Dump completed on 2026-01-01 00:00:00\n'
        ;;
    truncate)
        printf -- '-- MariaDB dump 11.8\nCREATE TABLE demo (id INT);\n'
        ;;
    sleep)
        printf -- '-- MariaDB dump 11.8\n'
        sleep "${DOCKER_STUB_SLEEP:-30}"
        printf -- '-- Dump completed on 2026-01-01 00:00:00\n'
        ;;
    fail)
        echo "stub: dump failed" >&2
        exit 1
        ;;
    *) echo "stub: unknown dump mode" >&2; exit 64 ;;
esac
"""

MARIADB_STUB = r"""\
#!/bin/sh
# Test stub for the mariadb client (restore). Verifies the credentials file.
cnf=
for a in "$@"; do
    case "$a" in
        --defaults-extra-file=*) cnf="${a#--defaults-extra-file=}" ;;
    esac
done
if [ -z "$cnf" ] || [ ! -f "$cnf" ]; then
    echo "stub: missing credentials file: $cnf" >&2
    exit 66
fi
if [ "$(stat -c %a "$cnf")" != "600" ]; then
    echo "stub: credentials file mode $(stat -c %a "$cnf"), expected 600" >&2
    exit 66
fi
if ! grep -Fxq "password=\"${MYSQL_ROOT_PASSWORD:-}\"" "$cnf"; then
    echo "stub: credentials file does not contain the expected password" >&2
    exit 66
fi
if [ "${DOCKER_STUB_RESTORE_FAILS:-}" = 1 ]; then
    echo "stub: restore failed" >&2
    exit 1
fi
echo "-- restored by stub"
"""


@pytest.fixture
def toolchain(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    stub_bin = tmp_path / "stub-bin"
    stub_bin.mkdir()
    for name, content in (
        ("docker", DOCKER_STUB),
        ("mariadb-dump", MARIADB_DUMP_STUB),
        ("mariadb", MARIADB_STUB),
    ):
        stub = stub_bin / name
        stub.write_text(content)
        stub.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{stub_bin}{os.pathsep}{env['PATH']}"
    env["DOCKER_STUB_STATE"] = str(state)
    env["DOCKER_STUB_LOG"] = str(tmp_path / "docker.log")
    env["DOCKER_STUB_DB_PASSWORD"] = "correct-password"

    def run(stack: str, **overrides):
        env.update({k: str(v) for k, v in overrides.items()})
        return subprocess.run(
            [str(SCRIPTS[stack])],
            env=env,
            cwd=backup_dir,
            capture_output=True,
            text=True,
            timeout=60,
        )

    return {
        "env": env,
        "state": state,
        "backup_dir": backup_dir,
        "log": tmp_path / "docker.log",
        "run": run,
    }


def artifacts(toolchain) -> list[str]:
    return sorted(p.name for p in toolchain["backup_dir"].iterdir())


def credentials_files(toolchain) -> list:
    """The credentials file carries the host PID, so assert via glob."""
    return list(toolchain["state"].glob("mariadb-backup.*.cnf"))


def wait_for(predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    pytest.fail("condition not met before timeout")


def interrupt(process: subprocess.Popen) -> int:
    """Send SIGINT to the whole process group and return the exit status."""
    os.killpg(os.getpgid(process.pid), signal.SIGINT)
    return process.wait(timeout=30)


def test_wordpress_backup_publishes_only_validated_dumps(toolchain):
    result = toolchain["run"]("wordpress")
    assert result.returncode == 0, result.stderr
    published = [n for n in artifacts(toolchain) if n.endswith(".sql")]
    assert len(published) == 1
    assert artifacts(toolchain) == published, f"stray files: {artifacts(toolchain)}"
    dump = (toolchain["backup_dir"] / published[0]).read_text()
    assert dump.rstrip("\n").endswith("-- Dump completed on 2026-01-01 00:00:00")
    # credentials file removed inside the "container"
    assert credentials_files(toolchain) == []


def test_nextcloud_backup_publishes_only_validated_dumps_and_clears_maintenance(toolchain):
    result = toolchain["run"]("nextcloud")
    assert result.returncode == 0, result.stderr
    assert not (toolchain["state"] / "maintenance").exists(), "maintenance mode left on"
    published = [n for n in artifacts(toolchain) if n.endswith(".sql")]
    assert len(published) == 1
    assert artifacts(toolchain) == published
    assert credentials_files(toolchain) == []


def test_nextcloud_backup_preserves_pre_existing_maintenance_mode(toolchain):
    (toolchain["state"] / "maintenance").touch()
    result = toolchain["run"]("nextcloud")
    assert result.returncode == 0, result.stderr
    assert (toolchain["state"] / "maintenance").exists(), "pre-existing mode was removed"
    assert "already enabled" in result.stdout


def test_nextcloud_enable_failure_leaves_no_artifacts(toolchain):
    result = toolchain["run"]("nextcloud", DOCKER_STUB_ENABLE_FAILS=1)
    assert result.returncode != 0
    assert artifacts(toolchain) == []
    assert not (toolchain["state"] / "maintenance").exists()
    assert credentials_files(toolchain) == []


@pytest.mark.parametrize("stack", ["wordpress", "nextcloud"])
def test_interrupted_dump_leaves_no_artifact(toolchain, stack):
    log = toolchain["log"]
    process = subprocess.Popen(
        [str(SCRIPTS[stack])],
        env=dict(toolchain["env"], DOCKER_STUB_DUMP="sleep", DOCKER_STUB_SLEEP="30"),
        cwd=toolchain["backup_dir"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        wait_for(lambda: log.exists() and "mariadb-dump" in log.read_text())
        status = interrupt(process)
    finally:
        if process.poll() is None:
            process.kill()
    assert status != 0
    assert artifacts(toolchain) == [], f"artifacts left: {artifacts(toolchain)}"
    if stack == "nextcloud":
        assert not (toolchain["state"] / "maintenance").exists(), "maintenance mode left on"
    assert credentials_files(toolchain) == []


def test_interrupted_enable_leaves_maintenance_mode_off(toolchain):
    log = toolchain["log"]
    process = subprocess.Popen(
        [str(SCRIPTS["nextcloud"])],
        env=dict(toolchain["env"], DOCKER_STUB_ENABLE_SLEEP="30"),
        cwd=toolchain["backup_dir"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        wait_for(lambda: (toolchain["state"] / "maintenance").exists())
        status = interrupt(process)
    finally:
        if process.poll() is None:
            process.kill()
    assert status != 0
    assert not (toolchain["state"] / "maintenance").exists(), "maintenance mode left on"
    assert artifacts(toolchain) == []


def test_truncated_dump_with_zero_exit_is_not_published(toolchain):
    result = toolchain["run"]("wordpress", DOCKER_STUB_DUMP="truncate")
    assert result.returncode != 0
    assert artifacts(toolchain) == []
    assert "incomplete" in result.stderr


def test_failing_dump_is_not_published(toolchain):
    result = toolchain["run"]("nextcloud", DOCKER_STUB_DUMP="fail")
    assert result.returncode != 0
    assert artifacts(toolchain) == []
    assert not (toolchain["state"] / "maintenance").exists()


def test_failing_maintenance_mode_cleanup_is_surfaced(toolchain):
    result = toolchain["run"]("nextcloud", DOCKER_STUB_DISABLE_FAILS=1)
    assert result.returncode != 0, "a failed --off must fail the script"
    # the dump itself was fine, so the backup exists
    assert [n for n in artifacts(toolchain) if n.endswith(".sql")]
    assert "maintenance:mode --off" in result.stderr


def test_no_misleading_credential_errors_when_preparation_failed(toolchain, tmp_path):
    # No docker binary at all: the script must fail before creating credentials
    # and must not try to remove a credentials file that never existed.
    env = dict(toolchain["env"])
    bare_bin = tmp_path / "bare-bin"
    bare_bin.mkdir()
    for tool in ("sh", "date", "tail", "grep", "mv", "wc", "rm", "mkdir", "sed"):
        src = shutil.which(tool, path=env["PATH"])
        (bare_bin / tool).symlink_to(src)
    env["PATH"] = str(bare_bin)
    result = subprocess.run(
        [str(SCRIPTS["wordpress"])],
        env=env,
        cwd=toolchain["backup_dir"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "docker is not installed" in result.stderr
    assert "could not remove" not in result.stderr
    assert artifacts(toolchain) == []


@pytest.mark.parametrize("stack", ["wordpress", "nextcloud"])
def test_failing_stage_cleanup_does_not_skip_credential_removal(toolchain, stack, tmp_path):
    """A failing `rm` of the staging file must not abort the EXIT trap: the
    credentials file (and Nextcloud maintenance mode) must still be cleaned up."""
    rm_stub_dir = tmp_path / "rm-stub-bin"
    rm_stub_dir.mkdir()
    real_rm = shutil.which("rm", path=toolchain["env"]["PATH"])
    rm_stub = rm_stub_dir / "rm"
    rm_stub.write_text(f'#!/bin/sh\nfor a in "$@"; do case "$a" in *.part) exit 1;; esac; done\nexec "{real_rm}" "$@"\n')
    rm_stub.chmod(0o755)
    env = dict(
        toolchain["env"],
        PATH=f"{rm_stub_dir}{os.pathsep}{toolchain['env']['PATH']}",
        DOCKER_STUB_DUMP="truncate",
    )
    result = subprocess.run(
        [str(SCRIPTS[stack])],
        env=env,
        cwd=toolchain["backup_dir"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert not (toolchain["state"] / "maintenance").exists()
    # the credentials file must be gone even though the stage-file rm failed
    assert not list(toolchain["state"].glob("mariadb-backup.*.cnf")), "credentials file leaked"
    assert "staging file" in result.stderr


def test_app_container_down_gives_clear_error_without_false_cleanup_error(toolchain):
    result = toolchain["run"]("nextcloud", DOCKER_STUB_APP_DOWN=1)
    assert result.returncode != 0
    assert "could not query Nextcloud maintenance mode" in result.stderr
    assert "could not disable Nextcloud maintenance mode" not in result.stderr
    assert artifacts(toolchain) == []
    assert not list(toolchain["state"].glob("mariadb-backup.*.cnf"))


def test_failing_credential_cleanup_is_surfaced(toolchain):
    result = toolchain["run"]("wordpress", DOCKER_STUB_RM_FAILS=1)
    assert result.returncode != 0, "a failed credential removal must fail the script"
    assert [n for n in artifacts(toolchain) if n.endswith(".sql")]


def readme_restore_block(stack: str) -> str:
    text = (REPO_ROOT / "README.md").read_text()
    start = text.index("# WordPress Setup") if stack == "wordpress" else text.index("# Nextcloud Setup")
    # End at the next top-level heading (robust against README sections
    # added/removed by other PRs, e.g. #24 removing the Watchtower section).
    end = text.index("# Nextcloud Setup") if stack == "wordpress" else text.index("\n# ", start + 1) + 1
    section = text[start:end]
    for match in re.finditer(r"```bash\n(.*?)```", section, re.S):
        block = textwrap.dedent(match.group(1))
        if "restore.cnf" in block:
            return block
    pytest.fail(f"no restore block found for {stack}")


@pytest.mark.parametrize("stack", ["wordpress", "nextcloud"])
def test_readme_restore_block_success(toolchain, stack):
    script = toolchain["backup_dir"] / "restore.sh"
    script.write_text(readme_restore_block(stack).replace("YYYY-MM-DD_HHMMSS", "test"))
    (toolchain["backup_dir"] / f"{stack}_db_backup_test.sql").touch()
    result = subprocess.run(
        ["sh", str(script)],
        env=toolchain["env"],
        cwd=toolchain["backup_dir"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == "", result.stderr
    assert "Restore OK" in result.stdout
    assert not (toolchain["state"] / "restore.cnf").exists(), "credentials file not removed"
    if stack == "nextcloud":
        assert not (toolchain["state"] / "maintenance").exists(), "Nextcloud not back online"


@pytest.mark.parametrize("stack", ["wordpress", "nextcloud"])
def test_readme_restore_block_failure(toolchain, stack):
    script = toolchain["backup_dir"] / "restore.sh"
    script.write_text(readme_restore_block(stack).replace("YYYY-MM-DD_HHMMSS", "test"))
    (toolchain["backup_dir"] / f"{stack}_db_backup_test.sql").touch()
    result = subprocess.run(
        ["sh", str(script)],
        env=dict(toolchain["env"], DOCKER_STUB_RESTORE_FAILS="1"),
        cwd=toolchain["backup_dir"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "restore failed" in result.stderr
    assert "missing credentials file" not in result.stderr
    assert "does not contain the expected password" not in result.stderr
    assert not (toolchain["state"] / "restore.cnf").exists(), "credentials file not removed"
    if stack == "nextcloud":
        assert (toolchain["state"] / "maintenance").exists(), (
            "Nextcloud must stay in maintenance mode after a failed restore"
        )


@pytest.mark.parametrize("stack", ["wordpress", "nextcloud"])
def test_planted_credentials_file_is_never_written(toolchain, stack):
    """A pre-existing file at the credentials path must abort the run
    (exclusive creation) instead of writing the root password into it."""
    toolchain["env"]["DOCKER_STUB_PREPLANT_CRED"] = "1"
    result = toolchain["run"](stack)
    assert result.returncode != 0
    assert "could not prepare credentials" in result.stderr
    planted = list(toolchain["state"].glob("mariadb-backup.*.cnf"))
    assert planted, "the planted credentials file must be left in place"
    for f in planted:
        assert f.read_text() == "", "the root password must not be written into it"
    assert not [n for n in artifacts(toolchain) if n.endswith(".sql")], "no backup artifact"
    if stack == "nextcloud":
        assert not (toolchain["state"] / "maintenance").exists(), (
            "maintenance mode must not be enabled after a failed credential preparation"
        )
