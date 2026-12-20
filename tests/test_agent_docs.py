"""Layer A: agent entrypoint and Phase-1 runbook contract (#40 phase 1).

The repository is operated by agents, so ``AGENTS.md`` is the entrypoint and
``docs/runbooks/`` carries the operational procedures. These guards check the
required structure (not just file existence): working order, validation
gates, rollout pattern, secrets rule, human tasks and the four mandatory
runbook sections.
"""

from __future__ import annotations

import re

from conftest import REPO_ROOT

AGENTS = REPO_ROOT / "AGENTS.md"
RUNBOOK_DIR = REPO_ROOT / "docs" / "runbooks"
RUNBOOKS = ("bootstrap-host.md", "reverse-proxy.md")
REQUIRED_SECTIONS = ("Prerequisites", "Steps", "Verification", "Rollback")


def markdown_sections(text: str) -> dict[str, str]:
    """Return ``## heading -> body`` mapping (body trimmed)."""
    sections: dict[str, str] = {}
    current: str | None = None
    lines: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            if current is not None:
                sections[current] = "\n".join(lines).strip()
            current = match.group(1)
            lines = []
        elif current is not None:
            lines.append(line)
    if current is not None:
        sections[current] = "\n".join(lines).strip()
    return sections


def test_agents_md_is_working_entrypoint_with_order_and_rollout_pattern():
    assert AGENTS.is_file(), "AGENTS.md must exist at the repository root"
    text = AGENTS.read_text(encoding="utf-8")
    assert len(text.splitlines()) > 20
    lowered = text.lower()

    assert "infrastructure" in lowered and "docker" in lowered
    assert "docs/runbooks/" in text
    assert "bootstrap → proxy → services" in text, (
        "working order must be documented as bootstrap → proxy → services"
    )
    for keyword in ("backup", "deploy", "verify", "rollback"):
        assert keyword in lowered, f"rollout pattern missing {keyword!r}"


def test_agents_md_documents_validation_gates_and_secrets_rule():
    text = AGENTS.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "pytest" in lowered, "tests gate must mention pytest"
    assert "yamllint" in lowered, "tests gate must mention yamllint"
    assert re.search(r"\b157 passed\b", lowered), (
        "AGENTS.md must state the current suite baseline (157 passed on this branch)"
    )
    assert "tests/" in text
    assert ".env" in text and "gitignored" in lowered
    assert "never commit" in lowered
    assert "Config.Env" in text, "docker inspect Config.Env warning must be documented"


def test_both_runbooks_have_required_sections_with_content():
    for name in RUNBOOKS:
        path = RUNBOOK_DIR / name
        assert path.is_file(), f"missing runbook docs/runbooks/{name}"
        sections = markdown_sections(path.read_text(encoding="utf-8"))
        for required in REQUIRED_SECTIONS:
            assert required in sections, f"{name}: missing section '## {required}'"
            assert len(sections[required]) >= 60, (
                f"{name}: section '## {required}' must contain actionable content"
            )
        positions = [list(sections).index(required) for required in REQUIRED_SECTIONS]
        assert positions == sorted(positions), (
            f"{name}: sections must appear in order {REQUIRED_SECTIONS}"
        )


def test_agents_md_references_docs_and_lists_human_tasks_first():
    text = AGENTS.read_text(encoding="utf-8")
    for reference in (
        "docs/runbooks/",
        "bootstrap-host.md",
        "reverse-proxy.md",
        "docs/port-matrix.yml",
        "docs/UPDATE_RUNBOOK.md",
        "LOCAL_NEXTCLOUD_DATA_DIR",
    ):
        assert reference in text, f"AGENTS.md missing reference {reference!r}"
    assert not re.search(r"(?<!LOCAL_)NEXTCLOUD_DATA_DIR", text), (
        "AGENTS.md must not use the wrong NEXTCLOUD_DATA_DIR name"
    )

    sections = markdown_sections(text)
    human = next(
        (body for title, body in sections.items() if "human" in title.lower()),
        None,
    )
    assert human is not None, "AGENTS.md needs a human-tasks section"
    for needle in ("Domain", "DNS", "Server", "Secrets"):
        assert needle.lower() in human.lower(), (
            f"human-tasks list missing {needle!r}"
        )
