"""Layer A: the documented database backup procedures must produce real
dumps and must never expose credentials in command-line arguments.

Regression guard for the P0 issue that replaced the non-functional
``mariadb -p${ROOT_PASSWORD} ... > backup.sql`` examples: the interactive
client never wrote a logical dump, failed dumps looked like valid backup
files and the root password showed up in shell history and the process list.
"""

from __future__ import annotations

import re
import subprocess

import yaml

from conftest import REPO_ROOT

README = REPO_ROOT / "README.md"
SCRIPTS = {
    "wordpress": REPO_ROOT / "wordpress" / "backup_db.sh",
    "nextcloud": REPO_ROOT / "nextcloud" / "backup_db.sh",
}

# A password passed as a command-line argument of a database/redis client,
# in every common spelling: -p$VAR, -p $VAR, -p"$VAR", -p${VAR},
# --password=$VAR, --password "$VAR", redis-cli -a$VAR / -a "$VAR" (same
# exposure as the backup commands: process list + history).
# Tool-scoped per line, so mkdir -p ${DIR} or ssh -p ${PORT} never match.
DB_TOOL_RE = re.compile(r"mariadb|mysql|redis-cli", re.IGNORECASE)
PASSWORD_ARG_RE = re.compile(r"""(?:^|[\s\"'=,(])(?:-p|--password|-a)(?:[=\s\"']*\$|[\"']\s*\$)""")


def password_arg_lines(text: str) -> list:
    return [
        line for line in text.splitlines()
        if DB_TOOL_RE.search(line) and PASSWORD_ARG_RE.search(line)
    ]

DUMP_FLAGS = (
    "--single-transaction",
    "--quick",
    "--routines",
    "--triggers",
    "--events",
)


def readme_section(stack: str) -> str:
    text = README.read_text()
    if stack == "wordpress":
        start = text.index("# WordPress Setup")
        end = text.index("# Nextcloud Setup")
    else:
        start = text.index("# Nextcloud Setup")
        # Section ends at the next top-level heading, so the test keeps
        # working when other PRs add or remove README sections (e.g. #24
        # removes the Watchtower section between Nextcloud and Boinc).
        end = text.index("\n# ", start + 1) + 1
    return text[start:end]


def test_backup_scripts_exist_executable_and_pass_posix_syntax_check():
    for stack, script in SCRIPTS.items():
        assert script.is_file(), f"{stack}: missing {script.relative_to(REPO_ROOT)}"
        assert script.stat().st_mode & 0o111, f"{stack}: {script.name} is not executable"
        assert script.read_text().splitlines()[0] == "#!/bin/sh", f"{stack}: bad shebang"
        result = subprocess.run(["sh", "-n", str(script)], capture_output=True, text=True)
        assert result.returncode == 0, f"{stack}: sh -n failed: {result.stderr}"


def test_scripts_dump_with_consistent_mode_and_protected_credentials_file():
    for stack, script in SCRIPTS.items():
        text = script.read_text()
        assert not password_arg_lines(text), f"{stack}: password used as CLI argument"
        assert "mariadb-dump" in text, f"{stack}: no mariadb-dump invocation"
        assert "--defaults-extra-file" in text, f"{stack}: credentials not passed via defaults file"
        assert "umask 077" in text, f"{stack}: credentials file not protected"
        for flag in DUMP_FLAGS:
            assert flag in text, f"{stack}: dump mode missing {flag}"


def test_scripts_stage_dumps_and_publish_atomically():
    """The dump must never be written to the final backup path before it has
    been validated: interrupted dumps would otherwise leave partial files
    under normal backup names."""
    for stack, script in SCRIPTS.items():
        text = script.read_text()
        assert 'stage_file="$BACKUP_DIR/.' in text, f"{stack}: dump not staged in a temp file"
        assert ".part" in text, f"{stack}: staging file not marked as partial"
        assert 'mv -f "$stage_file" "$backup_file"' in text, f"{stack}: no atomic publish"
        assert 'rm -f "$stage_file"' in text, f"{stack}: staging file not cleaned up"
        # the end marker must be checked as the LAST line of the dump
        assert 'tail -n 1 "$stage_file" | grep -q "^-- Dump completed on"' in text


def test_scripts_discard_incomplete_dumps_and_clean_up_credentials():
    for stack, script in SCRIPTS.items():
        text = script.read_text()
        assert "Dump completed on" in text, f"{stack}: dump not validated"
        assert "trap cleanup EXIT" in text, f"{stack}: credentials not cleaned up on exit"
        assert "trap 'exit 130' INT" in text, f"{stack}: SIGINT not routed through cleanup"
        assert "trap 'exit 143' TERM" in text, f"{stack}: SIGTERM not routed through cleanup"
        assert 'rm -f "$CRED_FILE"' in text, f"{stack}: credentials file not removed"
        # only remove the credentials file if this run actually created it
        assert 'if [ "$cred_prepared" = 1 ]' in text, f"{stack}: missing cred_prepared guard"
        # unique credentials file per run so parallel runs cannot clobber each other
        assert 'CRED_FILE="/var/tmp/mariadb-backup.$$.cnf"' in text


def test_nextcloud_backup_guarantees_maintenance_mode_is_restored():
    text = SCRIPTS["nextcloud"].read_text()
    assert "occ maintenance:mode --on" in text
    assert "occ maintenance:mode --off" in text
    # The --off call must live in the EXIT trap so failed/interrupted backups
    # cannot leave Nextcloud in maintenance mode.
    cleanup_body = text.split("cleanup() {", 1)[1].split("\n}", 1)[0]
    assert "maintenance:mode --off" in cleanup_body
    # Ownership must be recorded BEFORE the mode is switched on, so an
    # interruption during the switch-on is still cleaned up.
    assert text.index("we_enabled_maintenance=1") < text.index("occ maintenance:mode --on >/dev/null")
    # A failing --off must be surfaced, not swallowed.
    assert "could not disable Nextcloud maintenance mode" in cleanup_body


def compose_files() -> list:
    files = []
    for pattern in ("*/docker-compose*.yml", "*/docker-compose*.yaml", "*/compose.yml", "*/compose.yaml"):
        files.extend(REPO_ROOT.glob(pattern))
    return [f for f in sorted(set(files)) if not f.name.endswith((".local.yml", ".local.yaml"))]


def test_readme_uses_verified_dump_commands_and_no_password_arguments():
    text = README.read_text()
    assert not password_arg_lines(text), "README passes a password as CLI argument"
    assert "mariadb -u root" not in text, "README still uses the interactive client as dump tool"
    for stack in SCRIPTS:
        section = readme_section(stack)
        assert "./backup_db.sh" in section, f"{stack}: backup script not documented"
        assert "mariadb-dump" in section, f"{stack}: dump command not documented"
        assert "Dump completed on" in section, f"{stack}: dump validation not documented"
        assert "--defaults-extra-file=" in section, f"{stack}: restore not documented"
        assert f"{stack}_db_backup_" in section, f"{stack}: restore input not documented"
    nextcloud = readme_section("nextcloud")
    assert "maintenance:mode --on" in nextcloud
    assert "maintenance:mode --off" in nextcloud


def test_no_compose_command_passes_a_password_argument():
    """Container healthchecks run as root every few seconds and their command
    line is visible in the process list (`docker top`, /proc) - same exposure
    class the issue bans for the backup commands (also tracked in issue #47)."""
    problems = []
    for compose_file in compose_files():
        for line in password_arg_lines(compose_file.read_text()):
            problems.append(f"{compose_file}: password in a command-line argument: {line.strip()!r}")
    assert not problems, "\n".join(problems)


# Secret variable names must never be interpolated into a container process
# command line (healthcheck/command/entrypoint): docker compose substitutes
# ${...} before starting the process, so the real secret ends up in argv
# (docker top, ps, /proc, docker inspect). Escaped $$VAR is a runtime shell
# variable inside a script string, not compose interpolation, and is fine.
SECRET_VAR_RE = re.compile(
    r"(PASSWORD|PASSWD|SECRET|TOKEN|CREDENTIAL|API_?KEY|PRIVATE_?KEY)",
    re.IGNORECASE,
)
COMPOSE_VAR_RE = re.compile(
    r"\$\{(?P<braced>[A-Za-z_]\w*)[^}]*\}|\$(?P<bare>[A-Za-z_]\w*)"
)


def iter_process_argv_strings(service: dict):
    """Yield (field_name, string) for every process command-line field."""
    for field in ("command", "entrypoint"):
        value = service.get(field)
        if isinstance(value, str):
            yield field, value
        elif isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, str):
                    yield f"{field}[{index}]", item
    healthcheck = service.get("healthcheck")
    if isinstance(healthcheck, dict):
        test = healthcheck.get("test")
        if isinstance(test, str):
            yield "healthcheck.test", test
        elif isinstance(test, list):
            for index, item in enumerate(test):
                if isinstance(item, str):
                    yield f"healthcheck.test[{index}]", item


def compose_interpolated_secret_names(text: str) -> list[str]:
    # Remove compose's escaped dollar pairs first: $$REDIS_PASSWORD becomes a
    # literal $REDIS_PASSWORD at container runtime, not a compose substitution.
    scrubbed = text.replace("$$", "")
    names = []
    for match in COMPOSE_VAR_RE.finditer(scrubbed):
        name = match.group("braced") or match.group("bare")
        if SECRET_VAR_RE.search(name):
            names.append(name)
    return names


def test_no_compose_secret_interpolation_in_process_argv():
    """Layer A across ALL compose files (#47): a healthcheck, command or
    entrypoint must never contain a compose-interpolated ${SECRET} argument."""
    problems = []
    for compose_file in compose_files():
        doc = yaml.safe_load(compose_file.read_text()) or {}
        for service_name, service in (doc.get("services") or {}).items():
            for field, text in iter_process_argv_strings(service or {}):
                for var in compose_interpolated_secret_names(text):
                    problems.append(
                        f"{compose_file}: service '{service_name}' {field} "
                        f"interpolates secret ${{{var}}} into process argv"
                    )
    assert not problems, "\n".join(problems)


def test_nextcloud_redis_password_is_not_in_argv():
    doc = yaml.safe_load(
        (REPO_ROOT / "nextcloud" / "docker-compose.nextcloud.yml").read_text()
    )
    service = doc["services"]["nextcloud_redis"]
    command = service["command"]
    text = " ".join(command) if isinstance(command, list) else str(command)
    assert "--requirepass" not in text
    assert "${REDIS_PASSWORD}" not in text
    assert "$$REDIS_PASSWORD" in text
    assert "umask 077" in text
    assert "command -v gosu" in text, "must detect gosu (redis 6.x/7.x images)"
    assert "command -v su-exec" in text, "must detect su-exec (alpine redis images)"
    assert "command -v setpriv" in text, (
        "must detect setpriv: redis 8.x images (all variants) removed gosu"
        " in favor of setpriv (live crash loop 2026-12-20: redis:alpine"
        " floated to 8.2.x and shipped neither gosu nor su-exec)"
    )
    assert 'exec gosu redis redis-server "$$conf"' in text
    assert 'exec setpriv --reuid redis --regid redis --clear-groups' in text, (
        "setpriv flags must mirror the official redis 8.x entrypoint"
        " (SETPRIV=\"--reuid redis --regid redis --clear-groups\")"
    )
    assert 'exec su-exec redis redis-server "$$conf"' in text
    assert '"$$(id -u)" != "0"' in text and 'exec redis-server "$$conf"' in text, (
        "when the bootstrap already runs unprivileged (image/compose USER),"
        " it must exec redis-server directly instead of attempting a"
        " privileged drop"
    )
    assert 'conf="$$(mktemp /tmp/redis-XXXXXX)"' in text, (
        "a fresh unique conf path per start prevents a leftover mode-600"
        " redis-owned conf from a previous crashed start blocking the"
        " bootstrap from writing (observed as a crash loop on live)"
    )
    assert "chown redis:redis /data" in text, (
        "the bootstrap must chown /data: the image entrypoint only chowns it"
        " when redis-server is argv[0], so a fresh (root-owned) bind mount"
        " would let redis fail writing its RDB"
    )


def test_nextcloud_redis_image_is_series_pinned():
    """The redis image must pin a major.minor series, not a floating variant
    tag: on 2026-12-20 the floating ``alpine`` tag silently moved from the
    7.x to the 8.x image generation (Watchtower pulls it hourly), and the
    8.x images dropped gosu in favor of setpriv - which crash-looped the
    argv-free bootstrap twice on live (#71 -> #77) until the tool detection
    became generation-aware. A series pin keeps Watchtower patch-level
    updates while making a generation swap an explicit, reviewed change
    (same policy as the MARIADB_VERSION pin)."""
    compose = yaml.safe_load(
        (REPO_ROOT / "nextcloud" / "docker-compose.nextcloud.yml").read_text()
    )
    image = compose["services"]["nextcloud_redis"]["image"]
    env = {
        key: value
        for key, value in (
            line.split("=", 1)
            for line in (REPO_ROOT / "nextcloud" / "env.example")
            .read_text()
            .splitlines()
            if "=" in line and not line.lstrip().startswith("#")
        )
    }
    series_re = re.compile(r"^\d+\.\d+-alpine$")
    fallback = re.fullmatch(
        r"\$\{REDIS_VERSION:-(?P<default>[^}]+)\}(?:@sha256:[0-9a-f]{64})?",
        image.removeprefix("redis:"),
    )
    assert fallback and series_re.match(fallback["default"]), (
        "redis image must fall back to a major.minor series pin like"
        f" 'redis:${{REDIS_VERSION:-8.2-alpine}}', got: {image}"
    )
    assert series_re.match(env.get("REDIS_VERSION", "")), (
        "env.example REDIS_VERSION must be a major.minor series pin like"
        f" '8.2-alpine', got: {env.get('REDIS_VERSION')!r}"
    )
    assert env["REDIS_VERSION"] == fallback["default"], (
        "env.example and the compose fallback must agree on the redis series"
    )
