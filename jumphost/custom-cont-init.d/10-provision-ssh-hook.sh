#!/bin/bash
# Provision the restricted SSH tunnel account `ssh-hook` inside the
# linuxserver/openssh-server container.
#
# Background: the image renames its single built-in user to $USER_NAME at
# every container start and does not support additional users. A user
# created manually inside the container is lost on every recreate
# (watchtower image updates, `docker compose up -d`). This script runs at
# every container start via the linuxserver custom-cont-init.d hook
# (docker-compose.jumphost.yml binds ./custom-cont-init.d read-only into
# /custom-cont-init.d) and rebuilds the tunnel account from persistent
# state in the /config bind.
#
# Opt-in: provisioning runs only while /config/ssh-hook/authorized_keys
# exists and is non-empty. Delete the file and restart the container to
# disable the account.
#
# The account is tunnel-only (see the sshd_config.d drop-in written
# below): public-key auth, no TTY, no X11, no agent forwarding, only
# remote port forwards (SSH -R). Once the forwarded ports are settled,
# tighten this further with `PermitListen`.
#
# Convergence: this script must not depend on the ordering between
# init-custom-files and init-openssh-server-config. Every step is
# idempotent; worst case the sshd drop-in becomes active after one
# additional container restart.

set -eu

TUNNEL_USER="ssh-hook"
KEY_SRC="/config/ssh-hook/authorized_keys"
TUNNEL_HOME="/home/ssh-hook"
DROPIN_DIR="/config/sshd/sshd_config.d"
DROPIN="${DROPIN_DIR}/ssh-hook.conf"
MAIN_CONF="/config/sshd/sshd_config"

TUNNEL_SHELL="/sbin/nologin"
[ -x "${TUNNEL_SHELL}" ] || TUNNEL_SHELL="/bin/false"

# 1) Opt-in gate: no persistent key file -> account disabled.
if [ ! -s "${KEY_SRC}" ]; then
    echo "[ssh-hook] ${KEY_SRC} missing or empty; tunnel account disabled"
    exit 0
fi

# 2) System user. The password is set to an unusable hash instead of a
#    lock: sshd refuses public-key authentication for accounts whose
#    shadow entry is locked with a leading '!', but accepts accounts
#    with a hash that no password can ever match.
if ! id "${TUNNEL_USER}" >/dev/null 2>&1; then
    useradd --create-home --user-group --shell "${TUNNEL_SHELL}" "${TUNNEL_USER}"
    echo "[ssh-hook] user ${TUNNEL_USER} created"
fi
usermod --shell "${TUNNEL_SHELL}" --password '*' "${TUNNEL_USER}"

# 3) Home directory and authorized_keys, rebuilt from the persistent
#    source on every start (StrictModes requires tight permissions).
mkdir -p "${TUNNEL_HOME}/.ssh"
cp -f "${KEY_SRC}" "${TUNNEL_HOME}/.ssh/authorized_keys"
chown -R "${TUNNEL_USER}:${TUNNEL_USER}" "${TUNNEL_HOME}"
chmod go-w "${TUNNEL_HOME}"
chmod 700 "${TUNNEL_HOME}/.ssh"
chmod 600 "${TUNNEL_HOME}/.ssh/authorized_keys"

# 4) sshd drop-in with the tunnel-only restrictions.
mkdir -p "${DROPIN_DIR}"
cat > "${DROPIN}" <<'EOF'
# managed by jumphost/custom-cont-init.d/10-provision-ssh-hook.sh
Match User ssh-hook
    PermitTTY no
    X11Forwarding no
    AllowAgentForwarding no
    AllowTcpForwarding remote
EOF
chmod 644 "${DROPIN}"

# 5) Make sure the main sshd_config actually includes the drop-in.
#    init-openssh-server-config rewrites the Include line only when the
#    drop-in directory already exists when it runs; if it ran before us
#    on this start, activate the include ourselves. Only touch the main
#    config when it exists - the image creates it on first start and
#    must not be fooled into skipping the base copy.
if [ -f "${MAIN_CONF}" ] &&
   ! grep -q '^Include /config/sshd/sshd_config.d/\*.conf' "${MAIN_CONF}"; then
    sed -i -E 's@^#?Include /etc/ssh/sshd_config\.d/\*\.conf@Include /config/sshd/sshd_config.d/*.conf@' "${MAIN_CONF}"
    grep -q '^Include /config/sshd/sshd_config.d/\*.conf' "${MAIN_CONF}" \
        || printf '\nInclude /config/sshd/sshd_config.d/*.conf\n' >> "${MAIN_CONF}"
fi

echo "[ssh-hook] tunnel account provisioned (opt-in key file present)"
