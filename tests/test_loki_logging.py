"""Layer A: centralized container logging and first alert rules (issue #82).

* Every compose service has an active logging block (no dormant comments).
* The Docker loki logging driver runs in the host dockerd context, so every
  ``loki-url`` must be host-reachable (localhost) and never a container DNS
  name; Loki itself is published on 127.0.0.1 only (port matrix test).
* Labels carry container_name and stack (service) plus the matching tenant.
* Loki self-logging is avoided: loki/promtail keep rotated json-file logs.
* Loki retention (>= 30 days) is configured with a dedicated compactor volume.
* Alert rules/contact point/notification policy are provisioned from the repo
  and only rely on existing datasources (Loki + Prometheus/cAdvisor).
* README and Update Runbook document the plugin prerequisite, rollout order,
  SMTP placeholders and the journald follow-ups.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from conftest import REPO_ROOT, iter_compose_files

MONITORING_DIR = REPO_ROOT / "monitoring"
README = REPO_ROOT / "README.md"
RUNBOOK = REPO_ROOT / "docs" / "UPDATE_RUNBOOK.md"
PROVISIONING = MONITORING_DIR / "grafana" / "provisioning"

LOKI_PUSH_URL = "http://localhost:3100/loki/api/v1/push"
SELF_LOGGING_JSON = {("monitoring", "loki"), ("monitoring", "promtail")}


def _services():
    for compose_file in iter_compose_files(REPO_ROOT):
        doc = yaml.safe_load(compose_file.read_text()) or {}
        for service_name, service in (doc.get("services") or {}).items():
            yield compose_file, compose_file.parent.name, service_name, service


def test_every_compose_service_has_an_active_logging_block():
    problems = []
    seen_json_exemptions = set()
    for compose_file, stack, service_name, service in _services():
        context = f"{compose_file.relative_to(REPO_ROOT)}:{service_name}"
        logging = service.get("logging")
        if not isinstance(logging, dict):
            problems.append(f"{context}: missing active logging block")
            continue
        driver = logging.get("driver")
        options = logging.get("options") or {}
        if driver == "loki":
            if options.get("loki-url") != LOKI_PUSH_URL:
                problems.append(
                    f"{context}: loki-url must be host-reachable {LOKI_PUSH_URL!r}, "
                    f"got {options.get('loki-url')!r}"
                )
            for opt in ("loki-retries", "loki-batch-size", "loki-timeout"):
                if not options.get(opt):
                    problems.append(f"{context}: missing loki option {opt}")
            labels = str(options.get("loki-external-labels", ""))
            if "container_name={{.Name}}" not in labels or f"service={stack}" not in labels:
                problems.append(
                    f"{context}: loki-external-labels must contain "
                    f"container_name={{{{.Name}}}} and service={stack}, got {labels!r}"
                )
            if options.get("loki-tenant-id") != stack:
                problems.append(
                    f"{context}: loki-tenant-id must be {stack!r}, "
                    f"got {options.get('loki-tenant-id')!r}"
                )
        elif driver == "json-file":
            if (stack, service_name) not in SELF_LOGGING_JSON:
                problems.append(
                    f"{context}: json-file is only allowed for Loki self-logging services"
                )
            else:
                seen_json_exemptions.add((stack, service_name))
                if not options.get("max-size") or not options.get("max-file"):
                    problems.append(f"{context}: rotated json-file logging needs max-size/max-file")
        else:
            problems.append(f"{context}: unexpected logging driver {driver!r}")
    assert not problems, "\n".join(problems)
    assert seen_json_exemptions == SELF_LOGGING_JSON


def test_no_commented_out_logging_blocks_remain():
    for compose_file in iter_compose_files(REPO_ROOT):
        text = compose_file.read_text()
        assert not re.search(r"^\s*#\s*logging:\s*$", text, re.M), (
            f"{compose_file}: dormant commented-out logging block left behind"
        )


def test_no_loki_url_uses_container_dns_names():
    for compose_file in iter_compose_files(REPO_ROOT):
        text = compose_file.read_text()
        assert "monitoring_loki:3100" not in text, (
            f"{compose_file}: the loki driver runs on the host, "
            "container DNS names are not resolvable there"
        )


def test_loki_loopback_publication_and_compactor_volume():
    doc = yaml.safe_load((MONITORING_DIR / "docker-compose.monitoring.yml").read_text())
    loki = doc["services"]["loki"]
    assert loki.get("ports") == ["127.0.0.1:3100:3100"]
    volumes = [str(v) for v in loki.get("volumes") or []]
    assert any(v.endswith(":/loki/compactor") for v in volumes), (
        "compactor working directory needs its own persistent volume"
    )


def _parse_duration_hours(value: str) -> float:
    match = re.fullmatch(r"(\d+)([hdw])", str(value))
    assert match, f"unsupported Loki duration {value!r}"
    amount, unit = int(match.group(1)), match.group(2)
    return amount * {"h": 1, "d": 24, "w": 168}[unit]


def test_loki_retention_is_at_least_30_days():
    config = yaml.safe_load((MONITORING_DIR / "loki-config.yml").read_text())
    compactor = config.get("compactor") or {}
    limits = config.get("limits_config") or {}
    assert compactor.get("retention_enabled") is True
    assert compactor.get("delete_request_store") == "filesystem"
    assert compactor.get("working_directory") == "/loki/compactor"
    retention = limits.get("retention_period")
    assert retention is not None, "limits_config.retention_period is required"
    assert _parse_duration_hours(retention) >= 24 * 30, (
        f"Loki retention must be >= 30 days, got {retention!r}"
    )


def test_grafana_smtp_placeholders_are_wired_but_not_real_secrets():
    compose_text = (MONITORING_DIR / "docker-compose.monitoring.yml").read_text()
    env_text = (MONITORING_DIR / "env.example").read_text()
    doc = yaml.safe_load(compose_text) or {}
    grafana = doc["services"]["grafana"]
    assert any(
        str(v).endswith(":/etc/grafana/provisioning:ro")
        for v in grafana.get("volumes") or []
    ), "Grafana must mount the provisioned datasources/alert rules"
    env = "\n".join(str(e) for e in grafana.get("environment") or [])
    for var in (
        "GF_SMTP_ENABLED",
        "GF_SMTP_HOST",
        "GF_SMTP_USER",
        "GF_SMTP_PASSWORD",
        "GF_SMTP_FROM_ADDRESS",
        "ALERT_EMAIL_TO",
    ):
        assert var in env, f"Grafana environment missing {var}"
        assert re.search(rf"^{var}=", env_text, re.M), f"env.example missing {var}"
    # Placeholder only: no real credential values and SMTP opt-in is off by default.
    env_values = {}
    for line in env_text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key, value = stripped.split("=", 1)
            env_values[key.strip()] = value.strip()
    assert env_values["GF_SMTP_ENABLED"] == "false"
    assert env_values["GF_SMTP_HOST"] == "smtp.example.com:587"


def test_grafana_provisioning_files_and_alert_rules():
    datasources = yaml.safe_load((PROVISIONING / "datasources" / "datasources.yml").read_text())
    by_uid = {ds["uid"]: ds for ds in datasources["datasources"]}
    assert by_uid["prometheus"]["url"] == "http://prometheus:9090"
    assert by_uid["loki"]["url"] == "http://loki:3100"

    rules_doc = yaml.safe_load((PROVISIONING / "alerting" / "rules.yml").read_text())
    groups = rules_doc["groups"]
    assert groups and groups[0]["folder"]
    rules = {rule["uid"]: rule for group in groups for rule in group["rules"]}

    ban_rule = rules["fail2ban-ban-spike"]
    ban_data = ban_rule["data"][0]
    assert ban_data["datasourceUid"] == "loki"
    ban_expr = str(ban_data["model"]["expr"])
    assert "count_over_time" in ban_expr
    assert "Ban" in ban_expr
    assert "service=" in ban_expr

    restart_rule = rules["container-restart-outside-window"]
    restart_data = restart_rule["data"][0]
    assert restart_data["datasourceUid"] == "prometheus"
    restart_expr = str(restart_data["model"]["expr"])
    assert "container_last_seen" in restart_expr
    assert "container_start_time_seconds" in restart_expr
    assert "minute(" in restart_expr, (
        "Watchtower window guard must be minute-of-hour based (hourly HH:13:10 runs)"
    )
    assert "hour(" not in restart_expr, (
        "an hour()-based guard covers only one of the 24 hourly Watchtower windows"
    )
    assert "13" in restart_expr, "expected Watchtower window (HH:13) exclusion"

    stall_rule = rules["log-ingestion-stalled"]
    # The one rule where NoData firing IS the point: an empty sum() means
    # no container log lines arrived via the loki driver in 1 hour.
    # Grafana's NoDataState enum is Alerting|NoData|OK|KeepLast - anything
    # else (e.g. "Alert") makes provisioning fail with
    # "unknown NoData state option".
    assert stall_rule["noDataState"] == "Alerting", (
        "the stall rule must treat NoData as firing - no logs IS the alert"
    )
    stall_data = stall_rule["data"][0]
    assert stall_data["datasourceUid"] == "loki"
    stall_expr = str(stall_data["model"]["expr"])
    assert "count_over_time" in stall_expr
    assert "[1h]" in stall_expr, "stall rule must evaluate a 1 hour window"
    assert stall_data["relativeTimeRange"]["from"] == 3600
    assert '{service=~".+"}' in stall_expr, (
        "the stall rule must cover all stacks, not a fixed service list"
    )
    stall_threshold = stall_rule["data"][1]
    evaluators = [
        condition["evaluator"] for condition in stall_threshold["model"]["conditions"]
    ]
    assert evaluators, "stall rule threshold condition missing"
    assert evaluators[0]["type"] == "lt", "stall rule must alert BELOW a floor"
    assert evaluators[0]["params"] == [50]

    contacts = yaml.safe_load(
        (PROVISIONING / "alerting" / "contact-points.yml").read_text()
    )
    receivers = [
        receiver
        for cp in contacts["contactPoints"]
        for receiver in cp["receivers"]
    ]
    assert any(
        r["type"] == "email" and "${ALERT_EMAIL_TO}" in str(r["settings"].get("addresses"))
        for r in receivers
    )
    policies = yaml.safe_load(
        (PROVISIONING / "alerting" / "notification-policies.yml").read_text()
    )
    assert policies["policies"][0]["receiver"] == contacts["contactPoints"][0]["name"]


def test_readme_and_runbook_document_detection_path_and_followups():
    readme = README.read_text()
    for needle in (
        "docker plugin install grafana/loki-docker-driver",
        "--alias loki",
        "docker plugin ls",
        "127.0.0.1:3100",
        LOKI_PUSH_URL,
        "30 days",
        "GF_SMTP_",
        "grafana/provisioning",
        "fail2ban ban spike",
        "container_last_seen",
        "journald",
        "test notification",
    ):
        assert needle.lower() in readme.lower(), f"README missing {needle!r}"
    # Rollout order: plugin must exist before any stack is recreated.
    assert re.search(r"plugin.*before.*(recreat|stack|up)", readme, re.I | re.S), (
        "README must document plugin-before-stack-recreate order"
    )
    runbook = RUNBOOK.read_text()
    assert "Loki" in runbook and "alert" in runbook.lower()
    assert "README" in runbook
