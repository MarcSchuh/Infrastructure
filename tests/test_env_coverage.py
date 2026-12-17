"""Layer A: every ``${VAR}`` referenced by a compose file without a default
value must be documented in the stack's ``env.example``.

This catches drift between compose files and the env templates that users
copy to ``.env`` (following the README: ``cp env.example .env``). A variable
that is used but not documented silently expands to an empty string and
typically results in broken volume paths.
"""

from __future__ import annotations

import re

# ${VAR}, ${VAR:-default}, ${VAR-default}, ${VAR:?err}, ${VAR:?} ...
VAR_RE = re.compile(r"\$\{(\w+)((?::?[-+?][^}]*)?)\}")

ENV_KEY_RE = re.compile(r"^([A-Za-z_]\w*)=(.*)$")


def referenced_without_default(text: str) -> set[str]:
    """Variables referenced via ``${...}`` that have no fallback value."""
    missing = set()
    for match in VAR_RE.finditer(text):
        name, spec = match.group(1), match.group(2)
        has_default = spec.startswith(":-") or spec.startswith("-")
        if not has_default:
            missing.add(name)
    return missing


def documented_vars(env_example) -> set[str]:
    documented = set()
    for line in env_example.read_text().splitlines():
        line = line.strip()
        if line.startswith("#"):
            continue
        match = ENV_KEY_RE.match(line)
        if match:
            documented.add(match.group(1))
    return documented


def test_every_stack_has_env_example(compose_files):
    for compose_file in compose_files:
        env_example = compose_file.parent / "env.example"
        assert env_example.is_file(), f"missing env template: {env_example}"


def test_referenced_variables_are_documented(compose_files):
    problems = []
    for compose_file in compose_files:
        env_example = compose_file.parent / "env.example"
        used = referenced_without_default(compose_file.read_text())
        documented = documented_vars(env_example)
        undocumented = used - documented
        if undocumented:
            problems.append(
                f"{compose_file}: {sorted(undocumented)} not documented in {env_example.name}"
            )
    assert not problems, "\n".join(problems)
