"""Behavioural tests for firewall/docker-firewall.sh (issue #26): stubbed
ip/iptables/ip6tables log every call, so the exact rule set (both families,
WAN-scoped, pre-DNAT port match, drop last) and all failure paths are checked."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "firewall" / "docker-firewall.sh"

IP_STUB = r"""#!/bin/sh
echo "ip $*" >> "$FIREWALL_STUB_LOG"
if [ "${FIREWALL_STUB_IP_FAILS:-0}" = 1 ]; then
    exit 1
fi
exit 0
"""

FIREWALL_STUB = r"""#!/bin/sh
name="$(basename "$0")"
echo "$name $*" >> "$FIREWALL_STUB_LOG"
if [ "$1" = "-S" ] && [ "${FIREWALL_STUB_MISSING_CHAIN:-0}" = 1 ]; then
    exit 1
fi
if [ "${FIREWALL_STUB_FAIL_AT:-0}" != 0 ] && [ "$1" != "-S" ] && [ -n "${FIREWALL_STUB_CALLS_FILE:-}" ]; then
    # Count rule-modifying calls persistently across stub invocations.
    n=$(cat "$FIREWALL_STUB_CALLS_FILE" 2>/dev/null || echo 0)
    n=$((n + 1))
    echo "$n" > "$FIREWALL_STUB_CALLS_FILE"
    [ "$n" = "$FIREWALL_STUB_FAIL_AT" ] && exit 1
fi
exit 0
"""


@pytest.fixture
def stub(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "ip").write_text(IP_STUB)
    for name in ("iptables", "ip6tables"):
        (bindir / name).write_text(FIREWALL_STUB)
    for path in bindir.iterdir():
        path.chmod(0o755)
    log = tmp_path / "calls.log"

    def run(**env_overrides):
        env = dict(os.environ)
        if env_overrides.pop("STRICT_PATH", None):
            env["PATH"] = f"{bindir}:/usr/bin:/bin"
        else:
            env["PATH"] = f"{bindir}{os.pathsep}{env['PATH']}"
        env["FIREWALL_STUB_LOG"] = str(log)
        env.pop("WAN_INTERFACE", None)
        for key, value in env_overrides.items():
            env[key] = value
        result = subprocess.run(
            ["sh", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60
        )
        return result

    def calls() -> list[str]:
        if not log.exists():
            return []
        return [line for line in log.read_text().splitlines() if not line.startswith("ip ")]

    return {"run": run, "calls": calls, "log": log, "bindir": bindir}


# Call order per family: flush, then DROP first (fail-closed), then the
# allow rules inserted above it, established/related last so it ends up on
# top of the chain.
EXPECTED_RULES = [
    "-F DOCKER-USER",
    "-A DOCKER-USER -i eth0 -j DROP",
    "-I DOCKER-USER 1 -i eth0 -p tcp -m conntrack --ctorigdstport 80 -j RETURN",
    "-I DOCKER-USER 1 -i eth0 -p tcp -m conntrack --ctorigdstport 443 -j RETURN",
    "-I DOCKER-USER 1 -i eth0 -p tcp -m conntrack --ctorigdstport 1234 -j RETURN",
    "-I DOCKER-USER 1 -i eth0 -p tcp -m conntrack --ctorigdstport 5678 -j RETURN",
    "-I DOCKER-USER 1 -i eth0 -p udp -m conntrack --ctorigdstport 10000 -j RETURN",
    "-I DOCKER-USER 1 -i eth0 -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN",
]


def test_rules_applied_to_ipv4_and_ipv6(stub):
    result = stub["run"](WAN_INTERFACE="eth0")
    assert result.returncode == 0, result.stderr
    calls = stub["calls"]()
    for family in ("iptables", "ip6tables"):
        family_calls = [c for c in calls if c.startswith(family + " ")]
        assert family_calls == [f"{family} -S DOCKER-USER"] + [
            f"{family} {rule}" for rule in EXPECTED_RULES
        ], family_calls
    # Fail-closed ordering: the scoped DROP is the first rule after the
    # flush; every allow rule is inserted above it (never appended).
    for family in ("iptables", "ip6tables"):
        family_calls = [c for c in calls if c.startswith(family + " ")]
        assert family_calls[1] == f"{family} -F DOCKER-USER"
        assert family_calls[2] == f"{family} -A DOCKER-USER -i eth0 -j DROP"
        for call in family_calls[3:]:
            assert call.startswith(f"{family} -I DOCKER-USER 1 "), call


def test_policy_is_idempotent(stub):
    assert stub["run"](WAN_INTERFACE="eth0").returncode == 0
    first = stub["calls"]()
    assert stub["run"](WAN_INTERFACE="eth0").returncode == 0
    both = stub["calls"]()
    assert both == first + first


def test_missing_wan_interface_is_rejected(stub):
    result = stub["run"]()
    assert result.returncode != 0
    assert "WAN_INTERFACE is not set" in result.stderr
    assert stub["calls"]() == []


def test_invalid_wan_interface_is_rejected(stub):
    result = stub["run"](WAN_INTERFACE="eth0; rm -rf /")
    assert result.returncode != 0
    assert "invalid characters" in result.stderr
    assert stub["calls"]() == []


def test_nonexistent_wan_interface_is_rejected(stub):
    result = stub["run"](WAN_INTERFACE="eth0", FIREWALL_STUB_IP_FAILS="1")
    assert result.returncode != 0
    assert "does not exist on this host" in result.stderr
    assert stub["calls"]() == []


def test_missing_docker_user_chain_fails_loudly(stub):
    result = stub["run"](WAN_INTERFACE="eth0", FIREWALL_STUB_MISSING_CHAIN="1")
    assert result.returncode != 0
    assert "DOCKER-USER" in result.stderr
    # Nothing may have been flushed when the chain does not exist.
    assert not any("-F DOCKER-USER" in call for call in stub["calls"]())


def test_missing_ip6tables_binary_leaves_both_families_untouched(stub):
    (stub["bindir"] / "ip6tables").unlink()
    result = stub["run"](WAN_INTERFACE="eth0", STRICT_PATH="1")
    assert result.returncode != 0
    assert "ip6tables is not installed" in result.stderr
    calls = stub["calls"]()
    # IPv4 preflight only (-S) - nothing was flushed or changed.
    assert calls == ["iptables -S DOCKER-USER"], calls


def test_partial_apply_failure_stays_fail_closed(stub):
    """If an allow-rule insert fails mid-apply, the DROP rule must already
    be in place (over-blocking, never fail-open)."""
    calls_file = stub["log"].parent / "iptables_calls"
    # Rule-modifying calls: 1 = -F, 2 = -A DROP, 3 = first allow insert.
    result = stub["run"](
        WAN_INTERFACE="eth0", FIREWALL_STUB_FAIL_AT="3", FIREWALL_STUB_CALLS_FILE=str(calls_file)
    )
    assert result.returncode != 0
    ipv4 = [c for c in stub["calls"]() if c.startswith("iptables ")]
    assert "iptables -F DOCKER-USER" in ipv4
    assert "iptables -A DOCKER-USER -i eth0 -j DROP" in ipv4, (
        "the DROP rule must be applied before the allow inserts (fail-closed)"
    )
    assert not [c for c in stub["calls"]() if c.startswith("ip6tables -F")], (
        "the abort must happen before the second family is flushed"
    )
