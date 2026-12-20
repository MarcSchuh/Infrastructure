"""Layer A: certbot one-shot guard against bare `up` runs (issue #84).

The certbot service is a helper, not a daemon. A plain `docker compose up -d`
must not start it with the image's bare default command (which exits 1 and
leaves `certbot_le` Exited(1) behind). The chosen fix is a Compose profile:
`certbot` is skipped by plain `up`, and every documented/scripted explicit
invocation passes `--profile certbot`.
"""

from __future__ import annotations

import re
import subprocess

import yaml

from conftest import REPO_ROOT

PROXY_COMPOSE = REPO_ROOT / "proxy" / "docker-compose.proxy.yml"
RENEW_SCRIPT = REPO_ROOT / "proxy" / "scripts" / "renew-certificates.sh"
WRAPPER = REPO_ROOT / "scripts" / "compose.sh"
README = REPO_ROOT / "README.md"
RUNBOOK = REPO_ROOT / "docs" / "UPDATE_RUNBOOK.md"


def test_certbot_service_has_profile_guard_or_safe_default():
    doc = yaml.safe_load(PROXY_COMPOSE.read_text())
    certbot = doc["services"]["certbot"]
    profiles = certbot.get("profiles") or []
    command = certbot.get("command")
    assert "certbot" in profiles or command == ["certbot", "--version"], (
        "certbot needs profiles: ['certbot'] (Option 1) or a harmless explicit "
        "default command like ['certbot', '--version'] (Option 2)"
    )
    assert "certbot" in profiles, "this PR implements the profile guard (Option 1)"


def test_renewal_script_passes_the_certbot_profile_flag():
    text = RENEW_SCRIPT.read_text()
    assert "docker compose --profile certbot -f docker-compose.proxy.yml run --rm certbot" in text
    # Both the actual invocation and the actionable error hint must stay in sync.
    assert text.count("--profile certbot") >= 2
    assert "docker compose -f docker-compose.proxy.yml run --rm certbot" not in text
    result = subprocess.run(["sh", "-n", str(RENEW_SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_all_documented_certbot_invocations_include_the_profile_flag():
    readme = README.read_text()
    chosen = []
    for line in readme.splitlines():
        if "compose.sh proxy" in line and "certbot" in line:
            chosen.append(line)
            assert "--profile certbot" in line, (
                f"documented certbot invocation lacks --profile certbot: {line.strip()}"
            )
        if "docker compose" in line and "certbot" in line and "profiles" not in line:
            # Prose about plain up/profiles is fine; real invocations must
            # carry the profile flag (the one-shot note uses compose.sh).
            if "--profile certbot" not in line:
                assert "up -d" in line, (
                    f"documented docker compose certbot invocation lacks profile: {line.strip()}"
                )
    assert len(chosen) >= 4, "expected initial-issuance and renewal invocations in README"
    wrapper_help = WRAPPER.read_text()
    assert "compose.sh proxy --profile certbot run --rm certbot" in wrapper_help
    runbook = RUNBOOK.read_text()
    assert "--profile certbot" in runbook


def test_readme_documents_one_shot_semantics_and_stale_container_cleanup():
    readme = README.read_text()
    lowered = readme.lower()
    assert "one-shot helper" in lowered
    assert "skips it" in lowered
    assert "docker rm certbot_le" in readme
    assert "certbot-le" not in readme  # placeholder sanity: real container name used
    assert re.search(r"profiles:\s*\[\"certbot\"\]", readme) or "profile" in lowered
