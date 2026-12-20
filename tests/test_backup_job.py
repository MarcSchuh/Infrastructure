"""Layer A + local runtime checks for the hourly pre-Watchtower DB backup job
(#54): systemd units, script syntax/structure, gzip+schema verification,
locking, failure semantics and retention.
"""

from __future__ import annotations

import fcntl
import gzip
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from conftest import REPO_ROOT

BACKUP_DIR = REPO_ROOT / "backup"
SCRIPT = BACKUP_DIR / "backup-databases.sh"
SERVICE = BACKUP_DIR / "backup-databases.service"
TIMER = BACKUP_DIR / "backup-databases.timer"

STUB_BACKUP = r"""#!/bin/sh
set -eu
stack="$(basename "$(dirname "$0")")"
if [ "${STUB_FAIL:-}" = "$stack" ]; then
    echo "simulated $stack dump failure" >&2
    exit 1
fi
BACKUP_DIR="${BACKUP_DIR:?}"
file="$BACKUP_DIR/${stack}_db_backup_2026-01-01_000000.sql"
case "${STUB_MODE:-ok}" in
    ok)
        {
            printf -- '-- MariaDB dump 11.8\n'
            printf -- 'CREATE TABLE demo (id INT);\n'
            printf -- 'INSERT INTO demo VALUES (1);\n'
            printf -- '-- Dump completed on 2026-01-01 00:00:00\n'
        } > "$file"
        ;;
    noschema)
        {
            printf -- '-- MariaDB dump 11.8\n'
            printf -- 'INSERT INTO demo VALUES (1);\n'
            printf -- '-- Dump completed on 2026-01-01 00:00:00\n'
        } > "$file"
        ;;
    *) echo "unknown STUB_MODE" >&2; exit 64 ;;
esac
chmod 600 "$file"
bytes="$(wc -c < "$file")"
echo "Backup OK: $file ($bytes bytes)"
"""


def make_fake_repo(root: Path) -> Path:
    repo = root / "repo"
    for stack in ("nextcloud", "wordpress"):
        stack_dir = repo / stack
        stack_dir.mkdir(parents=True)
        script = stack_dir / "backup_db.sh"
        script.write_text(STUB_BACKUP)
        script.chmod(0o755)
    return repo


@pytest.fixture
def job(tmp_path: Path):
    repo = make_fake_repo(tmp_path)
    backup_dir = tmp_path / "db_backup"
    backup_dir.mkdir()
    env = dict(os.environ)
    env["INFRASTRUCTURE_REPO_DIR"] = str(repo)
    env["BACKUP_DIR"] = str(backup_dir)
    env["RETENTION_HOURS"] = "48"

    def run(**overrides):
        run_env = dict(env)
        run_env.update({k: str(v) for k, v in overrides.items()})
        return subprocess.run(
            [str(SCRIPT)],
            env=run_env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    return {"run": run, "backup_dir": backup_dir, "env": env, "repo": repo}


def test_backup_job_files_exist_executable_and_pass_posix_syntax_check():
    assert SCRIPT.is_file() and SCRIPT.stat().st_mode & 0o111, "backup script missing/not executable"
    assert SCRIPT.read_text().splitlines()[0] == "#!/bin/sh"
    result = subprocess.run(["sh", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    for unit in (SERVICE, TIMER):
        assert unit.is_file(), f"missing {unit.relative_to(REPO_ROOT)}"


def test_backup_script_structure():
    text = SCRIPT.read_text()
    assert "flock -n" in text, "overlapping runs must be refused with flock"
    assert "gzip -t" in text, "compressed dump integrity must be verified"
    assert "grep -c '^CREATE TABLE'" in text, "schema info must be verified per run"
    assert "Dump completed on" in text, "completion marker must be verified per run"
    assert "umask 077" in text
    assert "backup_db.sh" in text and "nextcloud" in text and "wordpress" in text
    assert "-mmin +" in text and "_db_backup_*.sql.gz" in text, "retention cleanup missing"
    assert "docker.sock" not in text


def test_backup_units_wiring_and_timer_before_watchtower_window():
    service = SERVICE.read_text()
    timer = TIMER.read_text()
    assert "ExecStart=/opt/Infrastructure/backup/backup-databases.sh" in service
    assert "Requisite=docker.service" in service and "Requires=docker.service" not in service
    assert "TimeoutStartSec=" in service
    assert "Unit=backup-databases.service" in timer
    assert "OnCalendar=*-*-* *:05:00" in timer
    assert "Persistent=false" in timer

    # Watchtower schedule: six-field cron `10 13 * * * *` -> every hour at
    # minute 13, second 10. Backup timer is hourly at minute 5, second 0.
    env_text = (REPO_ROOT / "watchtower" / "env.example").read_text()
    match = re.search(r"^SCHEDULE=(\d+)\s+(\d+)\s+(\*)\s+\*\s+\*\s+\*$", env_text, re.M)
    assert match, "watchtower SCHEDULE six-field hourly schedule not found"
    watch_second, watch_minute = int(match.group(1)), int(match.group(2))
    timer_match = re.search(r"OnCalendar=\*-\*-\* \*:(\d\d):(\d\d)", timer)
    assert timer_match
    backup_seconds = int(timer_match.group(1)) * 60 + int(timer_match.group(2))
    watch_seconds = watch_minute * 60 + watch_second
    assert 0 < watch_seconds - backup_seconds <= 15 * 60, (
        "backup timer must fire shortly before, not inside, the Watchtower window"
    )


def test_successful_run_publishes_only_verified_gzip_dumps(job):
    result = job["run"]()
    assert result.returncode == 0, result.stderr
    files = sorted(p.name for p in job["backup_dir"].iterdir())
    assert files == [
        ".backup-databases.lock",
        "nextcloud_db_backup_2026-01-01_000000.sql.gz",
        "wordpress_db_backup_2026-01-01_000000.sql.gz",
    ]
    for name in files[1:]:
        path = job["backup_dir"] / name
        assert path.stat().st_mode & 0o777 == 0o600
        with gzip.open(path, "rt") as handle:
            text = handle.read()
        assert "CREATE TABLE demo" in text
        assert "-- Dump completed on 2026-01-01 00:00:00" in text.rstrip("\n").splitlines()[-1]
    assert "Backup job OK" in result.stdout


def test_failed_stack_is_loud_but_other_stack_still_runs(job):
    result = job["run"](STUB_FAIL="nextcloud")
    assert result.returncode != 0
    assert "ERROR: nextcloud: database dump failed" in result.stderr
    names = sorted(p.name for p in job["backup_dir"].iterdir())
    assert "nextcloud_db_backup_2026-01-01_000000.sql.gz" not in names
    assert "wordpress_db_backup_2026-01-01_000000.sql.gz" in names
    assert not [n for n in names if n.endswith(".sql")]


def test_dump_without_schema_is_not_published(job):
    result = job["run"](STUB_MODE="noschema")
    assert result.returncode != 0
    assert "contains no CREATE TABLE" in result.stderr
    names = sorted(p.name for p in job["backup_dir"].iterdir())
    assert names == [".backup-databases.lock"]


def test_corrupt_gzip_stream_is_rejected(job, tmp_path):
    real_gzip = shutil.which("gzip")
    assert real_gzip
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    wrapper = stub_bin / "gzip"
    wrapper.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then\n'
        f'  "{real_gzip}" "$@" && printf garbage\n'
        "  exit $?\n"
        "fi\n"
        f'exec "{real_gzip}" "$@"\n'
    )
    wrapper.chmod(0o755)
    env = dict(job["env"], PATH=f"{stub_bin}{os.pathsep}{job['env']['PATH']}")
    result = subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode != 0
    assert "gzip integrity test failed" in result.stderr
    names = sorted(p.name for p in job["backup_dir"].iterdir())
    assert names == [".backup-databases.lock"]


def test_overlapping_run_is_refused_by_flock(job):
    lock_path = job["backup_dir"] / ".backup-databases.lock"
    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = job["run"]()
    assert result.returncode != 0
    assert "another backup run is already active" in result.stderr
    assert sorted(p.name for p in job["backup_dir"].iterdir()) == [".backup-databases.lock"]


def test_retention_removes_only_old_dump_artifacts(job):
    backup_dir = job["backup_dir"]
    old_mtime = time.time() - 2 * 3600
    old_gz = backup_dir / "nextcloud_db_backup_2020-01-01_000000.sql.gz"
    old_sql = backup_dir / "wordpress_db_backup_2020-01-01_000000.sql"
    unrelated = backup_dir / "keep-me.txt"
    for path in (old_gz, old_sql, unrelated):
        path.write_text("old")
        os.utime(path, (old_mtime, old_mtime))
    result = job["run"](RETENTION_HOURS="1")
    assert result.returncode == 0, result.stderr
    assert not old_gz.exists()
    assert not old_sql.exists()
    assert unrelated.exists(), "retention must only touch matching dump files"
    assert (backup_dir / "nextcloud_db_backup_2026-01-01_000000.sql.gz").exists()
    assert (backup_dir / "wordpress_db_backup_2026-01-01_000000.sql.gz").exists()
