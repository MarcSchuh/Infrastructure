"""Layer A: lint fail2ban jail references against the provisioning steps.

Regression tests for the monitoring_fail2ban crash-loop observed in the
first #85 rollout (2026-12-20): ``monitoring/grafana-jail.conf`` shipped an
``action`` line containing an absolute host path (a copy-paste artifact), and
the README provisioning copied ``grafana-filter.conf`` into ``filter.d/``
without renaming it to ``grafana.conf``.

fail2ban resolves actions and filters by *file name* inside the mounted
``action.d``/``filter.d`` directories, so both defects made the jail
unstartable and the container restart-looped with exit 255. These checks keep
the jail files and the provisioning copies consistent:

* every ``action``/``banaction`` reference must be a name (no absolute path)
  with a matching ``<name>.conf`` shipped in the repo,
* the README provisioning must produce ``filter.d/<name>.conf`` for every
  ``filter =`` reference of every shipped jail.

If a fail2ban built-in action (shipped inside the image, not the repo) is
ever referenced, add its name to ``BUILTIN_ACTIONS``.
"""

from __future__ import annotations

import configparser
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Jail configs shipped in the repo; both are provisioned into
# <data>/fail2ban/jail.d/. The jail file name itself does not matter to
# fail2ban, only the [section] and its references inside do.
JAIL_CONFIGS = [
    REPO_ROOT / "monitoring" / "grafana-jail.conf",
    REPO_ROOT / "nextcloud" / "nextcloud-jail.d.conf",
]

# Actions shipped inside the fail2ban image (not the repo). None are
# referenced today; extend only when a jail deliberately uses one.
BUILTIN_ACTIONS: set[str] = set()

README = REPO_ROOT / "README.md"

_ACTION_LINE = re.compile(r"^\s*(?:ban)?action\s*=\s*(?P<name>\S+)\s*$")
_FILTER_LINE = re.compile(r"^\s*filter\s*=\s*(?P<name>\S+)\s*$")


def _iter_jail_lines() -> list[tuple[Path, str]]:
    return [
        (jail, line)
        for jail in JAIL_CONFIGS
        for line in jail.read_text(encoding="utf-8").splitlines()
    ]


def test_jail_configs_are_parseable() -> None:
    for jail in JAIL_CONFIGS:
        parser = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
        parser.read(jail, encoding="utf-8")
        assert parser.sections(), f"{jail}: no jail section found"


def test_jail_actions_reference_shipped_files() -> None:
    """action/banaction must resolve to a <name>.conf shipped in the repo.

    Crash-loop root cause #1: an absolute host path as action reference.
    fail2ban looks actions up by file name inside action.d/ only.
    """
    for jail, line in _iter_jail_lines():
        match = _ACTION_LINE.match(line)
        if match is None:
            continue
        rel = jail.relative_to(REPO_ROOT)
        for action in match["name"].split(","):
            action = action.split("[")[0].strip()
            if not action or action in BUILTIN_ACTIONS:
                continue
            assert not action.startswith("/"), (
                f"{rel}: action {action!r} is an absolute path - fail2ban "
                "resolves actions by file name inside action.d/ only"
            )
            shipped = [
                path
                for path in REPO_ROOT.rglob(f"{action}.conf")
                if ".git" not in path.parts
            ]
            assert shipped, (
                f"{rel}: action {action!r} has no {action}.conf "
                "shipped in the repo"
            )


def test_jail_filters_resolve_via_provisioning_copy() -> None:
    """Every ``filter =`` must have a README cp step producing filter.d/<name>.conf.

    Crash-loop root cause #2: the filter was copied under its repo file name
    (grafana-filter.conf) instead of the name the jail references (grafana),
    so fail2ban could not find filter.d/grafana.conf.
    """
    pattern = re.compile(
        r"^\s*cp\s+(?P<source>\S+)\s+\S*filter\.d/(?P<target>[A-Za-z0-9._-]+)\s*$",
        re.MULTILINE,
    )
    readme_targets: dict[str, str] = {
        match["target"]: match["source"]
        for match in pattern.finditer(README.read_text(encoding="utf-8"))
    }

    for jail, line in _iter_jail_lines():
        match = _FILTER_LINE.match(line)
        if match is None:
            continue
        name = match["name"]
        rel = jail.relative_to(REPO_ROOT)
        assert f"{name}.conf" in readme_targets, (
            f"{rel}: filter {name!r} has no README provisioning step that "
            f"produces filter.d/{name}.conf (found: {sorted(readme_targets)})"
        )
        source_name = readme_targets[f"{name}.conf"]
        assert any(
            path.name == source_name
            for path in REPO_ROOT.rglob(source_name)
            if ".git" not in path.parts
        ), (
            f"{rel}: README copies {source_name!r} for filter {name!r}, "
            "but no such file exists in the repo"
        )
