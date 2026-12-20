"""Behavioural tests for proxy/scripts/renew-certificates.sh (issue #25):
stubbed docker CLI, stubbed sendmail, real openssl certificates. Covers the
success path (renew -> nginx -t -> reload, root-only key modes), every failure
path with alerts, and HOME/tilde handling (the systemd timer has no login
context)."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "proxy" / "scripts" / "renew-certificates.sh"

DOCKER_STUB = r"""#!/bin/sh
echo "docker $*" >> "$DOCKER_STUB_LOG"
case "$*" in
    *"compose --profile certbot -f docker-compose.proxy.yml run --rm certbot renew"*)
        if [ "${DOCKER_STUB_RENEW_FAILS:-}" = 1 ]; then
            echo "certbot: renewal failed" >&2
            exit 1
        fi
        exit 0
        ;;
    *"exec nginx_reverse_proxy nginx -t"*)
        if [ "${DOCKER_STUB_CONFIG_FAILS:-}" = 1 ]; then
            echo "nginx: configuration test failed" >&2
            exit 1
        fi
        exit 0
        ;;
    *"exec nginx_reverse_proxy nginx -s reload"*)
        if [ "${DOCKER_STUB_RELOAD_FAILS:-}" = 1 ]; then
            echo "nginx: reload failed" >&2
            exit 1
        fi
        exit 0
        ;;
    *)
        echo "stub: unexpected docker call: $*" >&2
        exit 64
        ;;
esac
"""

SENDMAIL_STUB = r"""#!/bin/sh
cat >> "$DOCKER_STUB_MAIL"
"""


def make_cert(path: Path, days: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(path.parent / "privkey.pem"),
            "-out", str(path),
            "-days", str(days),
            "-subj", "/CN=test.example.com",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )


@pytest.fixture
def env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    docker = bindir / "docker"
    docker.write_text(DOCKER_STUB)
    docker.chmod(0o755)
    sendmail = bindir / "sendmail"
    sendmail.write_text(SENDMAIL_STUB)
    sendmail.chmod(0o755)

    nginx_data = tmp_path / "nginx"
    cert_dir = nginx_data / "certbot-etc"
    (cert_dir / "live" / "example.com").mkdir(parents=True)
    (cert_dir / "archive" / "example.com").mkdir(parents=True)
    (cert_dir / "accounts").mkdir(parents=True)
    # make_cert creates privkey.pem next to fullchain.pem
    make_cert(cert_dir / "live" / "example.com" / "fullchain.pem", 90)
    shutil.move(
        str(cert_dir / "live" / "example.com" / "privkey.pem"),
        str(cert_dir / "archive" / "example.com" / "privkey1.pem"),
    )
    (cert_dir / "live" / "example.com" / "privkey.pem").symlink_to(
        "../../archive/example.com/privkey1.pem"
    )

    proxy_dir = tmp_path / "proxy"
    proxy_dir.mkdir()
    (proxy_dir / ".env").write_text(
        f"NGINX_DATA_DIR={nginx_data}\nNGINX_CONTAINER_NAME=nginx_reverse_proxy\n"
    )

    base_env = dict(os.environ)
    base_env.update(
        {
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "INFRASTRUCTURE_PROXY_DIR": str(proxy_dir),
            "DOCKER_STUB_LOG": str(tmp_path / "docker.log"),
            "DOCKER_STUB_MAIL": str(tmp_path / "mail.txt"),
        }
    )

    def run(**overrides):
        run_env = dict(base_env)
        run_env.update({k: str(v) for k, v in overrides.items()})
        return subprocess.run(
            ["sh", str(SCRIPT)],
            env=run_env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    return {
        "run": run,
        "cert_dir": cert_dir,
        "proxy_dir": proxy_dir,
        "bindir": bindir,
        "docker_log": tmp_path / "docker.log",
        "mail_file": tmp_path / "mail.txt",
    }


def docker_log(env) -> str:
    log = env["docker_log"]
    return log.read_text() if log.exists() else ""


def test_successful_renewal_reloads_nginx_and_restricts_keys(env):
    privkey = env["cert_dir"] / "archive" / "example.com" / "privkey1.pem"
    privkey.chmod(0o644)
    (env["cert_dir"] / "accounts").chmod(0o755)

    result = env["run"]()
    assert result.returncode == 0, result.stderr
    log = docker_log(env)
    assert "run --rm certbot renew" in log
    assert "--profile certbot" in log
    assert "nginx -t" in log
    assert "nginx -s reload" in log
    assert log.index("nginx -t") < log.index("nginx -s reload")
    # ACME data and private keys are readable by root only
    assert stat.S_IMODE(privkey.stat().st_mode) == 0o600
    assert stat.S_IMODE((env["cert_dir"] / "accounts").stat().st_mode) == 0o700
    assert not env["mail_file"].exists(), "no alert mail expected on success"


@pytest.mark.parametrize(
    ("stub_flag", "expected_error", "reload_attempted"),
    [
        ({"DOCKER_STUB_RENEW_FAILS": "1"}, "ERROR: certificate renewal failed", False),
        ({"DOCKER_STUB_CONFIG_FAILS": "1"}, "nginx configuration test failed", False),
        ({"DOCKER_STUB_RELOAD_FAILS": "1"}, "ERROR: nginx reload failed", True),
    ],
)
def test_docker_step_failures_alert_and_stop(env, stub_flag, expected_error, reload_attempted):
    result = env["run"](**stub_flag)
    assert result.returncode != 0
    assert expected_error in result.stderr
    assert ("nginx -s reload" in docker_log(env)) == reload_attempted
    assert env["mail_file"].exists()


def test_expiring_certificate_fails_and_alerts(env):
    make_cert(env["cert_dir"] / "live" / "example.com" / "fullchain.pem", 3)
    result = env["run"]()
    assert result.returncode != 0
    assert "ERROR: certificate expires within 21 days" in result.stderr
    assert "fullchain.pem" in result.stderr
    assert "nginx -s reload" in docker_log(env)  # reload happened before the expiry check
    assert env["mail_file"].exists()


def test_expiry_threshold_is_configurable(env):
    make_cert(env["cert_dir"] / "live" / "example.com" / "fullchain.pem", 3)
    result = env["run"](CERTBOT_EXPIRY_WARN_DAYS=1)
    assert result.returncode == 0, result.stderr


def test_no_certificates_warns_but_succeeds(env):
    shutil.rmtree(env["cert_dir"] / "live" / "example.com")
    result = env["run"]()
    assert result.returncode == 0, result.stderr
    assert "no certificates found" in result.stderr


def test_tilde_data_dir_requires_a_login_context(env):
    env["proxy_dir"].joinpath(".env").write_text("NGINX_DATA_DIR=~/nginx\n")

    # No login context (systemd): sourcing .env with an empty HOME would
    # silently turn ~/nginx into /nginx - the script must fail early with
    # an actionable message instead.
    result = env["run"](HOME="")
    assert result.returncode != 0
    assert "ERROR: proxy/.env has values based on '~' or $HOME" in result.stderr
    assert "absolute paths" in result.stderr
    assert not env["docker_log"].exists()
    assert env["mail_file"].exists()

    # Manual run from a login shell: HOME set -> the tilde expands.
    result = env["run"](HOME=str(env["cert_dir"].parents[1]))
    assert result.returncode == 0, result.stderr
    assert "nginx -s reload" in docker_log(env)


def test_relative_data_dir_is_rejected(env):
    env["proxy_dir"].joinpath(".env").write_text("NGINX_DATA_DIR=nginx\n")
    result = env["run"](HOME="")
    assert result.returncode != 0
    assert "absolute host path" in result.stderr
    assert not env["docker_log"].exists()


def test_tilde_in_comments_or_passwords_does_not_block_the_timer(env):
    env_file = env["proxy_dir"] / ".env"
    env_file.write_text(
        "# note: certificate paths use ~ only in this comment\n"
        f"NGINX_DATA_DIR={env['cert_dir'].parent}\n"
        "DB_PASSWORD=not~a~path\n"
    )
    result = env["run"](HOME="")
    assert result.returncode == 0, result.stderr


def test_export_and_home_variable_values_are_rejected_without_home(env):
    env_file = env["proxy_dir"] / ".env"
    for line in (
        "export NGINX_DATA_DIR=~/nginx\n",
        "NGINX_DATA_DIR=$HOME/nginx\n",
        'NGINX_DATA_DIR="${HOME}/nginx"\n',
    ):
        env_file.write_text(line)
        result = env["run"](HOME="")
        assert result.returncode != 0, line
        assert "ERROR: proxy/.env has values based on" in result.stderr, line
        assert not env["docker_log"].exists(), line


def test_missing_certificate_directory_is_explicit(env):
    shutil.rmtree(env["cert_dir"])
    result = env["run"]()
    assert result.returncode != 0
    assert "certificate directory" in result.stderr
    assert "initial issuance" in result.stderr
    assert not env["docker_log"].exists()


def test_invalid_expiry_threshold_is_rejected(env):
    result = env["run"](CERTBOT_EXPIRY_WARN_DAYS="twentyone")
    assert result.returncode != 0
    assert "CERTBOT_EXPIRY_WARN_DAYS must be a whole number" in result.stderr
    assert not env["docker_log"].exists()


def test_missing_env_file_fails_with_explicit_message(env):
    env["proxy_dir"].joinpath(".env").unlink()
    result = env["run"]()
    assert result.returncode != 0
    assert "ERROR: NGINX_DATA_DIR must be set" in result.stderr
    assert not env["docker_log"].exists()


def test_alerts_survive_without_sendmail(env):
    (env["bindir"] / "sendmail").unlink()
    result = env["run"](DOCKER_STUB_RENEW_FAILS=1)
    assert result.returncode != 0
    assert "ERROR: certificate renewal failed" in result.stderr
    assert not env["mail_file"].exists()


def test_wrong_proxy_dir_alerts_instead_of_failing_silently(env):
    """A wrong INFRASTRUCTURE_PROXY_DIR / ExecStart path must produce the
    documented ERROR line and alert mail, not a bare shell error."""
    result = env["run"](
        INFRASTRUCTURE_PROXY_DIR="/nonexistent-proxy-dir",
        NGINX_DATA_DIR=str(env["cert_dir"].parent),
    )
    assert result.returncode != 0
    assert "ERROR: could not enter the proxy directory" in result.stderr
    assert "INFRASTRUCTURE_PROXY_DIR" in result.stderr
    assert docker_log(env) == "", "no docker step may run without the proxy directory"
    assert env["mail_file"].exists(), "the failure must also alert by mail"
