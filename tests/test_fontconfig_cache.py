"""Layer A: nextcloud_app and collabora need a writable fontconfig cache (#100).

Both containers logged "Fontconfig error: No writable cache directories"
several times per day because the default cache locations are not writable
for the runtime user. Pointing ``XDG_CACHE_HOME`` at a directory under
``/tmp`` keeps fontconfig writable even when the root filesystem is mounted
read-only.
"""

from __future__ import annotations

import yaml

from conftest import REPO_ROOT

COMPOSE = REPO_ROOT / "nextcloud" / "docker-compose.nextcloud.yml"
SERVICES = ("nextcloud_app", "collabora")
EXPECTED_ENV = "XDG_CACHE_HOME=/tmp/.fontconfig-cache"


def _environment_entries(service: dict) -> list[str]:
    environment = service.get("environment") or {}
    if isinstance(environment, dict):
        return [f"{key}={value}" for key, value in environment.items()]
    return [str(entry) for entry in environment]


def test_nextcloud_app_and_collabora_have_writable_fontconfig_cache():
    doc = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    services = doc.get("services") or {}
    problems = []
    for name in SERVICES:
        assert name in services, f"{COMPOSE.name}: missing service {name!r}"
        entries = _environment_entries(services[name])
        if EXPECTED_ENV not in entries:
            problems.append(
                f"{COMPOSE.name}: service {name!r} must set environment "
                f"{EXPECTED_ENV!r} (got {entries!r})"
            )
    assert not problems, "\n".join(problems)
