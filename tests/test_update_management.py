"""Layer A: update-management policy for issue #24.

Watchtower (or any scheduled component able to autonomously recreate production
containers) must stay out of the repository: unattended application and
database major upgrades had no reviewed process, no coordination between
containers of one stack and no recovery path (Nextcloud upgrades one major at
a time; MariaDB major upgrades are one-way).

These tests pin the replacement in place:

* no stack ships an auto-updater (any scheduled component that recreates
  containers on its own),
* the README no longer claims that containers update themselves,
* every stack follows the reviewed update process documented in
  ``docs/UPDATE_RUNBOOK.md`` - one runbook section per compose stack, with
  backup, update, verification and rollback/restore guidance.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from conftest import REPO_ROOT, iter_compose_files

RUNBOOK = REPO_ROOT / "docs" / "UPDATE_RUNBOOK.md"

# Any container image that autonomously replaces other containers.
AUTO_UPDATER_IMAGE_RE = re.compile(r"watchtower|containrrr|ouroboros|pyouroboros", re.IGNORECASE)

# Claims the README must no longer make about automatic container updates.
FORBIDDEN_README_PHRASES = (
    "no manual update is required",
    "for automatic updates",
)

# Every runbook section must document these steps for its stack.
REQUIRED_SECTION_STEPS = (
    "**Backup:**",
    "**Update:**",
    "**Verify:**",
    "**Rollback/restore:**",
)


def runbook_sections() -> dict[str, str]:
    """Map lower-cased stack name -> section text of docs/UPDATE_RUNBOOK.md."""
    text = RUNBOOK.read_text()
    sections: dict[str, str] = {}
    matches = list(re.finditer(r"^## (.+)$", text, re.MULTILINE))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        title = match.group(1).strip()
        # The stack name is the first word: "Proxy (nginx and Certbot)" -> proxy
        stack = re.split(r"[\s(]", title)[0].lower()
        sections[stack] = text[match.start() : end]
    return sections


def test_no_auto_updater_stack_exists():
    assert not (REPO_ROOT / "watchtower").exists(), "the watchtower stack is back"
    problems = []
    for compose_file in iter_compose_files(REPO_ROOT):
        for service_name, service in (yaml.safe_load(compose_file.read_text()).get("services") or {}).items():
            image = str(service.get("image") or "")
            if AUTO_UPDATER_IMAGE_RE.search(image):
                problems.append(
                    f"{compose_file}: service '{service_name}' runs auto-updater image '{image}'"
                )
    assert not problems, "\n".join(problems)


def test_readme_no_longer_promises_automatic_updates():
    text = (REPO_ROOT / "README.md").read_text()
    for phrase in FORBIDDEN_README_PHRASES:
        assert phrase.lower() not in text.lower(), f"README still claims: '{phrase}'"
    assert "docs/UPDATE_RUNBOOK.md" in text, "README must link the update runbook"


def test_every_compose_stack_has_a_runbook_section(compose_files):
    sections = runbook_sections()
    problems = []
    for compose_file in compose_files:
        stack = compose_file.parent.name
        if stack not in sections:
            problems.append(f"{compose_file}: no '## {stack}' section in {RUNBOOK}")
            continue
        for step in REQUIRED_SECTION_STEPS:
            if step not in sections[stack]:
                problems.append(f"{compose_file}: runbook section '{stack}' lacks '{step}'")
    assert not problems, "\n".join(problems)


def iter_env_example_assignments():
    """Non-comment assignment lines of every stack's env.example - the natural
    config location whose copy (.env) the containers consume via env_file."""
    for env_file in sorted(REPO_ROOT.glob("*/env.example")):
        for line in env_file.read_text().splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key, value = stripped.split("=", 1)
                yield env_file, f"{key.strip()}={value.strip()}"


def test_no_scheduled_unit_recreates_containers():
    """Issue #24 acceptance criterion: no scheduled (systemd timer) unit may
    autonomously pull, recreate or replace production containers - host-side
    updaters are as forbidden as in-Docker ones."""
    for timer in sorted(REPO_ROOT.glob("*/systemd/*.timer")):
        text = timer.read_text()
        unit_name = next(
            (l.split("=", 1)[1].strip() for l in text.splitlines() if l.startswith("Unit=")),
            timer.stem + ".service",
        )
        unit = timer.with_name(unit_name)
        assert unit.exists(), f"{timer}: referenced unit {unit_name} is not shipped"
        for line in unit.read_text().splitlines():
            if not line.startswith("ExecStart="):
                continue
            script_name = Path(line.split("=", 1)[1].strip().split()[0]).name
            for script in REPO_ROOT.glob(f"*/scripts/{script_name}"):
                body = script.read_text()
                for command_line in body.splitlines():
                    if "docker compose" in command_line or "docker-compose" in command_line:
                        # (?<!-) keeps the --rm flag of the legitimate
                        # one-shot `docker compose run --rm certbot renew` out.
                        assert not re.search(r"(?<!-)\b(pull|up|restart|stop|start|create|rm)\b|--force-recreate", command_line), (
                            f"{script}: scheduled unit {timer.stem} may not pull, recreate "
                            "or replace containers (docs/UPDATE_RUNBOOK.md)"
                        )


def test_no_automatic_database_upgrades_configured(compose_files):
    """MARIADB_AUTO_UPGRADE runs an unattended MariaDB migration at container
    start on any image version change - it must stay disabled."""
    problems = []
    for compose_file in compose_files:
        for line in compose_file.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            value = stripped.lstrip("- ").strip()
            if value.startswith("MARIADB_AUTO_UPGRADE") and value != "MARIADB_AUTO_UPGRADE=0":
                problems.append(f"{compose_file}: still enables '{value}'")
    # env.example is the template for .env, which the containers consume via
    # env_file - a value there silently re-enables the migration.
    for env_file, assignment in iter_env_example_assignments():
        if assignment.startswith("MARIADB_AUTO_UPGRADE") and assignment != "MARIADB_AUTO_UPGRADE=0":
            problems.append(f"{env_file}: still enables '{assignment}'")
    assert not problems, "\n".join(problems)


def test_runbook_documents_nextcloud_and_database_upgrade_limits():
    text = RUNBOOK.read_text()
    # Nextcloud: one major version at a time, no silent retries to newer majors.
    assert "one major" in text.lower()
    assert "newer major" in text.lower()
    # Coordinated upgrades: stack components are upgraded together.
    assert "coordinated" in text.lower()
    # After an irreversible database migration only a tested restore is valid.
    assert "only valid recovery" in text.lower()
    assert "downgrading mariadb" in text.lower()
