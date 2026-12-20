"""Layer A: hardening requirements for the documented reverse-tunnel client (#69).

The backup server dials out to the jumphost. A remote-forward bind failure must
terminate ssh (``ExitOnForwardFailure=yes``) so systemd (``Restart=on-failure``)
reconnects instead of leaving a connected-but-broken tunnel. The documented
client must not depend on an ssh-agent, must stay generic (placeholders, no
real hostnames) and must explain how tunnel liveness is monitored (#35).
"""

from __future__ import annotations

import re

from conftest import REPO_ROOT

README = (REPO_ROOT / "README.md").read_text()

HARDENED_SSH = (
    "ssh -N -R <JUMP_PORT>:localhost:22 jumphost@<ssh.example.com> -p 2222 "
    "-o ExitOnForwardFailure=yes -o ServerAliveInterval=60 "
    "-o ServerAliveCountMax=3"
)


def client_setup_section() -> str:
    start = README.index("## Client Setup")
    end = README.index("## Usage", start)
    return README[start:end]


def reverse_tunnel_section() -> str:
    start = README.index("### Reverse Tunnel (Backup Server Access)")
    end = README.index("### Fail2ban Setup", start)
    return README[start:end]


def test_client_setup_documents_hardened_command_and_unit_sketch():
    section = client_setup_section()
    assert HARDENED_SSH in section, "hardened client command is missing"
    assert "ExecStart=/usr/bin/" + HARDENED_SSH in section, (
        "systemd unit must use the hardened ssh invocation"
    )
    assert "-o ExitOnForwardFailure=yes" in section
    assert "ServerAliveInterval=60" in section
    assert "ServerAliveCountMax=3" in section
    assert "Restart=on-failure" in section
    assert "RestartSec=10" in section
    assert "Type=simple" in section
    assert "WantedBy=multi-user.target" in section
    assert "Restart=always" not in section, (
        "old always-restart unit must be replaced by Restart=on-failure"
    )


def test_client_setup_drops_ssh_agent_indirection():
    section = client_setup_section()
    lowered = section.lower()
    assert "no ssh-agent" in lowered or "no ssh agent" in lowered
    assert "SSH_AUTH_SOCK" not in section
    invocation = re.compile(r"(?m)^\s*(eval\b.*ssh-agent|ssh-agent\s+-)")
    assert not invocation.search(section), "documented client must not start ssh-agent"


def test_tunnel_docs_are_generic_and_use_placeholders():
    for section in (client_setup_section(), reverse_tunnel_section()):
        assert "<ssh.example.com>" in section
        assert "<JUMP_PORT>" in section
        assert "your-domain.com" not in section, "replace legacy generic domain with placeholder"


def test_reverse_tunnel_section_requires_exit_on_forward_failure():
    section = reverse_tunnel_section()
    assert "ExitOnForwardFailure=yes" in section
    assert "Client Setup" in section


def test_tunnel_liveness_is_documented_with_probe_and_monitoring_reference():
    section = client_setup_section()
    assert "### Tunnel Liveness" in section
    assert "remote port forwarding failed" in section
    assert "Port probe" in section or "port probe" in section.lower()
    assert "nc -zv" in section
    assert "Dead-man's-switch" in section or "dead-man" in section.lower()
    assert "#35" in section, "liveness note must reference monitoring issue #35"
    assert "systemctl is-active ssh-tunnel" in section
