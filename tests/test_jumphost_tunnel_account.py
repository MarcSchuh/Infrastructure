"""Layer A: the jumphost SSH tunnel account provisioning is wired up.

Pins the contract between docker-compose.jumphost.yml and
jumphost/custom-cont-init.d/10-provision-ssh-hook.sh: the linuxserver
custom-cont-init.d hook executes the script at every container start, so
the opt-in ``ssh-hook`` account survives container recreates (watchtower
image updates) instead of vanishing with the container layer.
"""

from __future__ import annotations

import os
import re

import yaml

from conftest import REPO_ROOT

JUMPHOST_COMPOSE = REPO_ROOT / "jumphost" / "docker-compose.jumphost.yml"
SCRIPT = REPO_ROOT / "jumphost" / "custom-cont-init.d" / "10-provision-ssh-hook.sh"
HOOK_TARGET = "/custom-cont-init.d"


def test_provisioning_script_is_executable():
    assert SCRIPT.is_file(), f"missing provisioning script: {SCRIPT}"
    assert os.access(SCRIPT, os.X_OK), (
        "provisioning script must carry the executable bit in git "
        "(the baseimage hook skips non-executable files)"
    )


def test_compose_mounts_script_dir_read_only_into_container():
    doc = yaml.safe_load(JUMPHOST_COMPOSE.read_text()) or {}
    volumes = (doc.get("services") or {}).get("jumphost", {}).get("volumes") or []
    mounts = [v for v in volumes if str(v).split(":")[-2:] == [HOOK_TARGET, "ro"]]
    assert len(mounts) == 1, (
        f"jumphost must bind the repo script dir to {HOOK_TARGET}:ro exactly once"
    )
    source = ":".join(str(mounts[0]).split(":")[:-2])
    assert "custom-cont-init.d" in source, "mount source must resolve to the repo script dir"


def test_script_provisions_opt_in_account_safely():
    text = SCRIPT.read_text()
    assert "/config/ssh-hook/authorized_keys" in text, (
        "provisioning must be opt-in on a persistent key file under /config"
    )
    assert "usermod" in text and "'*'" in text, (
        "password must be set to an unusable hash - sshd rejects public-key "
        "auth for accounts locked with a leading '!' in the shadow file"
    )
    assert "Match User ssh-hook" in text, "sshd restrictions must be scoped to the tunnel user"
    assert "AllowTcpForwarding remote" in text, "tunnel account must only allow remote forwards"
    assert not re.search(r"\b(?:apk|apt(?:-get)?|yum|dnf)\s+(?:add|install)\b", text), (
        "container-start provisioning must not install packages (Layer A policy)"
    )
