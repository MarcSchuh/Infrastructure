"""Layer A: Watchtower self-update policy and independent watchdog (issue #67).

Watchtower stays a self-updater (no enable=false label); the decision, its
rationale and its failure-mode trade-off are documented. A silently broken
Watchtower is detected by Grafana-provisioned rules delivered through the
issue #82 e-mail path (Grafana SMTP, never a call to Watchtower):

* Loki rule: no session completion line within one hourly window + tolerance.
* Prometheus/cAdvisor rule: ``container_last_seen{name="watchtower"}`` stale or
  absent.
"""

from __future__ import annotations

import re

import yaml

from conftest import REPO_ROOT

COMPOSE = REPO_ROOT / "watchtower" / "docker-compose.watchtower.yml"
RULES = (
    REPO_ROOT
    / "monitoring"
    / "grafana"
    / "provisioning"
    / "alerting"
    / "watchtower-watchdog.yml"
)
README = REPO_ROOT / "README.md"
RUNBOOK = REPO_ROOT / "docs" / "UPDATE_RUNBOOK.md"


def _rules_by_uid():
    doc = yaml.safe_load(RULES.read_text())
    assert doc["apiVersion"] == 1
    groups = doc["groups"]
    assert len(groups) == 1
    group = groups[0]
    assert group["folder"] == "Infrastructure", "must share the #82 alert folder"
    assert group["orgId"] == 1
    assert group["name"] == "watchtower-watchdog"
    return {rule["uid"]: rule for rule in group["rules"]}


def test_watchtower_is_deliberately_self_updating_and_proxy_stays_manual():
    doc = yaml.safe_load(COMPOSE.read_text())
    services = doc["services"]
    watchtower_labels = services["watchtower"].get("labels") or {}
    proxy_labels = services["socket-proxy"].get("labels") or {}
    if isinstance(watchtower_labels, list):
        watchtower_labels = dict(item.split("=", 1) for item in watchtower_labels)
    if isinstance(proxy_labels, list):
        proxy_labels = dict(item.split("=", 1) for item in proxy_labels)
    assert watchtower_labels.get("com.centurylinklabs.watchtower.enable") != "false", (
        "Watchtower's documented policy is to keep self-updating"
    )
    assert proxy_labels.get("com.centurylinklabs.watchtower.enable") == "false"
    env = "\n".join(str(e) for e in services["watchtower"].get("environment") or [])
    assert "SCHEDULE=${SCHEDULE:-10 13 * * * *}" in env
    # 90 minutes / 2 hours are both larger than the hourly window.
    assert "5400" in RULES.read_text() and "7200" in RULES.read_text()


def test_watchtower_watchdog_rules_use_independent_grafana_path():
    rules = _rules_by_uid()
    assert set(rules) == {
        "watchtower-no-successful-run",
        "watchtower-container-missing",
    }

    loki = rules["watchtower-no-successful-run"]
    assert loki["noDataState"] == "Alerting", (
        "absence of completion logs must page, not stay silent"
    )
    assert loki["execErrState"] == "Error"
    loki_data = loki["data"]
    assert loki_data[0]["datasourceUid"] == "loki"
    expr = str(loki_data[0]["model"]["expr"])
    assert "count_over_time" in expr
    assert 'service="watchtower"' in expr
    assert "Update session completed" in expr, "current nickfedor/watchtower log line"
    assert "Session done" in expr, "legacy Watchtower v1 log line"
    assert "[2h]" in expr, "expected hourly window plus tolerance"
    threshold = loki_data[1]["model"]["conditions"][0]["evaluator"]
    assert threshold == {"params": [1], "type": "lt"}
    assert int(loki["for"].rstrip("m")) >= 5

    prom = rules["watchtower-container-missing"]
    # Secondary signal: no series on cAdvisor deployments without Docker names
    # (masked /run) must not page forever; the Loki rule is the primary check.
    assert prom["noDataState"] == "OK"
    prom_data = prom["data"]
    assert prom_data[0]["datasourceUid"] == "prometheus"
    prom_expr = str(prom_data[0]["model"]["expr"])
    assert "container_last_seen" in prom_expr
    assert 'name="watchtower"' in prom_expr
    assert prom_data[1]["model"]["conditions"][0]["evaluator"] == {
        "params": [5400],
        "type": "gt",
    }

    # No notification URL / SMTP credential and no call to Watchtower here:
    # delivery is Grafana's #82 email-alerts contact point.
    text = RULES.read_text()
    assert "WATCHTOWER_NOTIFICATION" not in text
    assert "smtp://" not in text
    assert "email-alerts" in text


def test_readme_documents_self_update_decision_tradeoff_and_watchdog():
    readme = README.read_text()
    section = readme.split("# Watchtower Setup", 1)[1].split(
        "# Database Backups and Recovery", 1
    )[0]
    lowered = section.lower()
    assert "watchtower's own update policy" in lowered
    assert "watchtower updates itself" in lowered
    assert "enable=false" in section
    assert "security" in lowered and "manual update" in lowered
    assert "trade-off" in lowered
    assert "failure notifications" in lowered
    assert "Liveness watchdog (independent of Watchtower)" in section
    for needle in (
        "watchtower-no-successful-run",
        "watchtower-container-missing",
        "Update session completed",
        "Session done",
        "container_last_seen",
        'name="watchtower"',
        "watchtower-watchdog.yml",
        "email-alerts",
        "2 hours",
        "90 minutes",
        "independent of Watchtower",
    ):
        assert needle in section, f"README Watchtower section missing {needle!r}"
    # Public repo: placeholder-style, no personal domains or hardcoded SMTP URLs.
    assert not re.search(r"https?://[a-z0-9.-]+\.(?:de|com|net|org)\b", section)
    watchdog = section.split("### Liveness watchdog", 1)[1]
    assert "smtp://" not in watchdog
    assert "smtp.example" not in watchdog


def test_runbook_documents_watchdog_and_rollback_of_policy():
    runbook = RUNBOOK.read_text()
    assert "## Watchtower Update Watchdog" in runbook
    for needle in (
        "com.centurylinklabs.watchtower.enable=false",
        "watchtower-no-successful-run",
        "watchtower-container-missing",
        "container_last_seen",
        "email-alerts",
        "independent of Watchtower",
    ):
        assert needle in runbook, f"UPDATE_RUNBOOK missing {needle!r}"
