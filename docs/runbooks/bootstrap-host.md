# Runbook: Bootstrap Host

Derived from the `Server Setup` section of `README.md`. Use this runbook to
bring a fresh Ubuntu host to the reviewed baseline: SSH access, Docker, the
two-layer firewall, Fail2ban, the external Docker networks and the Loki
logging-driver plugin. Service stacks (proxy, Nextcloud, Jitsi, ...) are
deployed afterwards via their runbooks.

## Prerequisites

- Ubuntu server (tested with 24.04) with sudo access and an SSH login.
- A domain with controllable DNS (see `Domain Configuration` in `README.md`);
  point the required hostnames (and wildcard if used) at the server IP.
- Repository checkout on the host, run from the repository root.
- Docker Engine + Compose plugin package source available (`docker-ce`,
  `docker-ce-cli`, `containerd.io`, `docker-buildx-plugin`,
  `docker-compose-plugin`).
- Approved external port list from `docs/port-matrix.yml`: 22/tcp (host SSH),
  80/tcp and 443/tcp (proxy), 10000/udp (Jitsi JVB), 2222/tcp and 2223/tcp
  (jumphost). Everything else is internal-only or loopback.
- For Redis-backed Nextcloud: plan to persist `vm.overcommit_memory = 1`
  (e.g. `/etc/sysctl.d/99-redis.conf`, then `sysctl --system`).

## Steps

1. **Create the admin user and harden SSH** (replace `<user>` with your
   login name; do not disable root/password login until key login works):

   ```bash
   sudo adduser <user>
   sudo usermod -aG sudo <user>
   ssh-keygen -t ed25519 -f "id_<name>"
   ssh-copy-id -i "id_<name>.pub" <user>@<ip_address>
   ```

   Test an interactive SSH login as `<user>`, confirm `sudo -v` works, then
   set `PasswordAuthentication no` in `/etc/ssh/sshd_config` and restart
   `sshd`.

2. **Install Docker and add the admin user to the Docker group:**

   ```bash
   sudo apt update
   sudo apt install docker-ce docker-ce-cli containerd.io \
     docker-buildx-plugin docker-compose-plugin
   sudo usermod -aG docker "$USER"
   ```

   Log out/in (or use `newgrp docker`) so the group membership takes effect;
   `docker compose version` must work without sudo.

3. **Create the external Docker networks used by the stacks:**

   ```bash
   docker network create proxy_network
   docker network create jitsi_network
   docker network create nextcloud_network
   ```

4. **Configure UFW for host-local services and document approved ports**
   (Docker-published ports bypass `INPUT`; step 5 enforces those):

   ```bash
   sudo apt install ufw
   sudo ufw allow 22/tcp      # host SSH
   sudo ufw allow 80/tcp      # proxy/nginx HTTP (ACME + redirect)
   sudo ufw allow 443/tcp     # proxy/nginx HTTPS
   sudo ufw allow 10000/udp   # jitsi/jvb media
   sudo ufw allow 2222/tcp    # jumphost SSH endpoint
   sudo ufw allow 2223/tcp    # jumphost reverse-tunnel endpoint
   sudo ufw enable
   ```

   Keep these rules in sync with `docs/port-matrix.yml`; do not open
   databases, Redis, Prometheus, Grafana or Loki on the WAN address.

5. **Install the DOCKER-USER firewall service** (only after Docker is
   running; it enforces the same approved list for Docker-published IPv4/IPv6
   traffic):

   ```bash
   sudo cp firewall/env.example /etc/default/docker-firewall  # set WAN_INTERFACE
   sudo install -m 755 firewall/docker-firewall.sh /usr/local/sbin/docker-firewall.sh
   sudo cp firewall/docker-firewall.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now docker-firewall.service
   ```

   The service re-applies rules after every boot/Docker restart
   (`After=docker.service`, `PartOf=docker.service`). Inter-container traffic
   on `br-*`/`docker0` is unaffected.

6. **Install and configure host Fail2ban for SSH:**

   ```bash
   sudo apt install fail2ban
   sudo cp /etc/fail2ban/jail.conf /etc/fail2ban/jail.local
   ```

   Enable the `[sshd]` jail in `/etc/fail2ban/jail.local` (aggressive filter,
   `maxretry = 3`, `findtime = 3600`, `bantime = 1200`) and start it:

   ```bash
   sudo systemctl enable --now fail2ban
   ```

7. **Install the Docker Loki logging-driver plugin before creating any
   stack** (most compose services use `driver: loki`; without it `up` fails
   with `no log driver named 'loki'`):

   ```bash
   docker plugin install grafana/loki-docker-driver:latest \
     --alias loki --grant-all-permissions
   ```

   Fresh-host ordering: install/enable the plugin first, then start the
   monitoring stack so Loki listens on `127.0.0.1:3100` (see `monitoring/`
   and the Monitoring runbook/compose setup), and only then start or recreate
   the other stacks. The plugin is a host prerequisite and is not a Compose
   image.

8. **Set the Redis host sysctl prerequisite:**

   ```bash
   echo 'vm.overcommit_memory = 1' | sudo tee /etc/sysctl.d/99-redis.conf
   sudo sysctl --system
   ```

## Verification

- `docker version` and `docker compose version` succeed without sudo.
- `docker network ls` lists `proxy_network`, `jitsi_network` and
  `nextcloud_network`.
- `sudo ufw status` shows exactly the approved host ports; `sudo iptables -S
  DOCKER-USER` and `sudo ip6tables -S DOCKER-USER` contain the shipped
  policy; `systemctl status docker-firewall.service` is active.
- `systemctl status fail2ban` is active and `sudo fail2ban-client status sshd`
  reports the jail.
- `docker plugin ls` shows `loki` with `ENABLED true` and `ACTIVE true`.
- `sysctl vm.overcommit_memory` returns `1`.

## Rollback

- Keep backups of changed host files before editing:
  `/etc/ssh/sshd_config`, `/etc/default/docker-firewall`,
  `/etc/systemd/system/docker-firewall.service`, `/etc/fail2ban/jail.local`,
  `/etc/sysctl.d/99-redis.conf`.
- **SSH access regression**: restore the previous `sshd_config`, validate
  with `sshd -t` and reload/restart `sshd`. Keep the old session open until
  the new login is proven.
- **Firewall regression**: `sudo systemctl disable --now
  docker-firewall.service` restores Docker's previous behaviour, but removes
  the DOCKER-USER policy for published ports; restore the previous service
  file/default and re-enable as soon as the fault is understood. Do not
  disable UFW while the host is reachable from the WAN.
- **Fail2ban/plugin/sysctl**: restore the backed-up config or remove the
  added drop-in, then reload the unit (`systemctl restart fail2ban`,
  `sysctl --system`); `docker plugin disable loki && docker plugin rm loki`
  only if no stack is using the `loki` driver.
- **Networks**: remove only unused networks with `docker network rm <name>`
  after confirming no containers are attached; never remove networks under a
  running stack.
