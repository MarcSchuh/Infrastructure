# Infrastructure Repository

This repository serves as an infrastructure example for using Docker Compose to deploy services such as Jitsi, WordPress, and Nextcloud. 
It aims to provide a lightweight introduction to these tools and demonstrate the benefits of Infrastructure as Code.

## Status

> [!WARNING]
> This repository is currently in beta status.

## Tests

The repository ships a test suite that validates the compose files and service configurations:

* **Layer A (static checks, pure Python):** compose file naming conventions, network consistency (used ⊆ declared, no stale declarations), `env.example` coverage for every `${VAR}` reference, structural sanity (image/build present, healthchecks have a test command), Docker daemon access policy (no `docker.sock` or parent-directory mounts except the Watchtower stack's read-only socket proxy (#57), rootfs readers must mask `/run`, no package installs at container start), port-exposure policy (compose ports ↔ `docs/port-matrix.yml` ↔ firewall allowlist, no internal-only Jitsi ports published, README UFW section documents the Docker bypass and all approved ports)
* **Layer B (Docker CLI):** every compose file passes `docker compose config` with the environment assembled from the `env.example` templates
* **Layer C (Docker daemon):** `nginx -t` for the shipped proxy configuration tree and for each service config individually, `promtool check config` for Prometheus, `loki -verify-config` for Loki

To run the suite locally (Layers A and B need Python 3 and the Docker CLI, Layer C additionally needs a running Docker daemon):

```bash
python -m pip install pytest pyyaml
python -m pytest tests/ -v
```

Tests that require unavailable tooling are skipped automatically. The same suite runs in CI on every PR and push to `main` (see `.github/workflows/tests.yml`).

## Overview
This repository provides a comprehensive infrastructure setup using Docker Compose to deploy various services including:
- Jitsi (Video Conferencing)
- WordPress (Content Management)
- Nextcloud (File Sharing & Collaboration)
- Monitoring Stack (Loki, Prometheus, Grafana)
- Additional utilities (Watchtower, Jumphost, BOINC)

The goal is to demonstrate Infrastructure as Code practices while providing a lightweight, maintainable solution for self-hosted services.

## Prerequisites

### System Requirements
- Linux server (tested with Ubuntu 24.04)
- Internet domain with DNS control
- Docker Compose v2.33.1 or later
- Open firewall ports (see Firewall Configuration)

### Required Docker Plugins

Every stack ships an **active** logging block using the Docker `loki`
logging driver (issue #82). The driver is not built into Docker - it is a
host-side **plugin**. Install it **before** creating or recreating any
stack; without it every `up` aborts with
`logger: no log driver named 'loki'`:

```bash
docker plugin install grafana/loki-docker-driver:latest --alias loki --grant-all-permissions
docker plugin ls   # loki: ENABLED true, ACTIVE true
```

Rollout order when enabling this from scratch or on an existing host:
1. Start the monitoring stack so Loki listens on `127.0.0.1:3100` (see
   *Monitoring* below).
2. Install and enable the `loki` plugin (above).
3. Only **then** recreate the other stacks (`./scripts/compose.sh <stack> up -d`).

Why loopback and why the order: the logging driver runs in the host dockerd
context, where container DNS names such as `monitoring_loki` do not resolve.
Loki is therefore published on `127.0.0.1:3100` only (recorded as a
`loopback` entry in `docs/port-matrix.yml`, never reachable from the WAN), and
every compose logging block pushes to `http://localhost:3100/loki/api/v1/push`.

### Domain Configuration
Ensure your domain's DNS settings are properly configured to point to your server's IP address.
This usually means to add a few entries to your DNS zone (with `<domain>` being "your-domain.com" and the `<server_ip_address>` you got from your server provider):
Name: `$DOMAIN`, TTL: 86400, Type: A, Priority: 0, Data: `<server_ip_address>`
Name: `www.<domain>`, TTL: 86400, Type: A, Priority: 0, Data: `<server_ip_address>`
Name: `*.<domain>`, TTL: 86400, Type: A, Priority: 0, Data: `<server_ip_address>`

### Recommended Ubuntu Server Setup
Using the root account is generally not recommended, therefore one should create a new user (replace `<user>` with the name it is supposed to have below) with sudo rights and disable the root user login (after verifying that the new user works as intended).
- `sudo adduser <user>`
- Give the new user sudo rights: `usermod -aG sudo <user>`
- Check that logging in works with the new user and that it has sudo rights, e.g. via `sudo -v`
- Add a ssh-key for easier connection (replace `<name>`):
    - Create a ssh keypair on your local machine (in the .ssh folder): `ssh-keygen -t ed25519 -f "id_<name>"`
    - Copy the public ssh key to the server: `scp id_<name>.pub <user>@<ip_address>:id_<name>.pub`
    - Add the file to the list of authorized keys on the server (create .ssh folder in the folder of the `<user>` on the server if necessary): `cat id_<name>.pub >> .ssh/authorized_keys`
    - Create config entry locally for the server (here with "vps" as the host name):
        ```
        Host vps
        Hostname <server_ip_address>
        User <user>
        IdentityFile ~/.ssh/id_<name>
        ```
    - Access the server from the command line via: ssh vps
- After having set up a different login method (e.g. via ssh key) one can deactivate the option to log in via a password. To do so open `/etc/ssh/sshd_config` and set `PasswordAuthentication` to `no`. Restart sshd by `service sshd restart`.

> **Security Note**: It's highly recommended to disable password authentication for SSH and use only public key authentication.

## Compose Deployment Wrapper

Deploy and operate every stack through `scripts/compose.sh` from the repository root instead of calling `docker compose -f ...` directly:

```bash
# Usage: ./scripts/compose.sh <stack> <compose-args...>

# examples
./scripts/compose.sh nextcloud up -d
./scripts/compose.sh proxy --profile certbot run --rm certbot certonly ...
```

The wrapper owns the `-f` file set per stack:

- `nextcloud`: `nextcloud/docker-compose.nextcloud.yml` **plus** the required local overlay `nextcloud/docker-compose.nextcloud.local.yml`
- all other stacks (`boinc`, `jitsi`, `jumphost`, `monitoring`, `proxy`, `watchtower`, `wordpress`): only their `*/docker-compose.<stack>.yml`

It refuses caller-supplied `-f`/`--file`/`-p`/`--project-name`/`--project-directory` options and ignores `COMPOSE_FILE`, so an invocation cannot silently use a different file set.

> [!WARNING]
> **Nextcloud** requires the local overlay `nextcloud/docker-compose.nextcloud.local.yml` (gitignored, e.g. storage-box volume mounts) on **every** invocation. Starting Nextcloud without it would silently recreate the containers without the overlay volumes and overrides. `scripts/compose.sh` fails safe: if the overlay file is missing, it aborts before calling Docker instead of continuing without it. Create the overlay file (a minimal `services: {}` is enough if no overrides are needed) before deploying Nextcloud.

## Server Setup
This section describes the general server setup necessary for then deploying the services like Jitsi, Nextcloud and so on.

### Firewall Configuration

The authoritative list of externally reachable ports (protocol, bind address,
purpose, owner) lives in [docs/port-matrix.yml](docs/port-matrix.yml).

**Docker publishes container ports below UFW `INPUT`**: UFW rules do not
restrict ports published by containers
(<https://docs.docker.com/engine/network/packet-filtering-firewalls/#docker-and-ufw>).
The firewall therefore has two layers:

1. **UFW** for host-local services and as explicit documentation of all
   approved ports (SSH, HTTP/HTTPS, Jitsi JVB media, jumphost):
```bash
sudo apt install ufw
sudo ufw allow 22/tcp      # host SSH
sudo ufw allow 80/tcp      # proxy/nginx (HTTP)
sudo ufw allow 443/tcp     # proxy/nginx (HTTPS)
sudo ufw allow 10000/udp   # jitsi/jvb media
sudo ufw allow 2222/tcp    # jumphost SSH endpoint
sudo ufw allow 2223/tcp    # jumphost reverse tunnel endpoint
sudo ufw enable
```

2. **DOCKER-USER policy** for IPv4 and IPv6 (enforces the approved ports for
   all Docker-published traffic; install the shipped service):
```bash
sudo cp firewall/env.example /etc/default/docker-firewall   # set WAN_INTERFACE
sudo install -m 755 firewall/docker-firewall.sh /usr/local/sbin/docker-firewall.sh
sudo cp firewall/docker-firewall.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now docker-firewall.service
```
   In the `DOCKER-USER` chain (iptables and ip6tables) it allows established
   connections and the approved ports from the port matrix arriving on
   `WAN_INTERFACE`, and drops everything else. Inter-container traffic
   (`br-*`/`docker0`) is unaffected. The service runs `After=docker.service`
   (`PartOf=docker.service`), so the rules are reapplied at every boot and
   whenever Docker is restarted.

   **Install this service only after completing the Docker Setup below** -
   it requires a running Docker daemon.

   **IPv6 note:** with Docker's default `userland-proxy=true` and IPv4-only
   bridge networks, IPv6 connections to published ports are handled by the
   host `docker-proxy` and pass through `INPUT`, where **UFW** enforces the
   same approved port list (UFW manages IPv6 by default: `IPV6=yes` in
   `/etc/default/ufw`). The shipped `ip6tables` DOCKER-USER rules implement
   the identical policy and become the IPv6 enforcement point once the
   Docker bridge networks are IPv6-enabled (`docker network create --ipv6`);
   see the IPv6 decision in `docs/port-matrix.yml`.

3. Verify firewall status:
```bash
sudo ufw status
sudo iptables -S DOCKER-USER
sudo ip6tables -S DOCKER-USER
systemctl status docker-firewall.service
```

Internal-only ports (Jitsi Prosody 5222/5347/5280, Jitsi web 8000/8443,
databases, ...) are not published at all; they communicate over the Docker
networks.

### Reverse Tunnel (Backup Server Access)

The backup server at home sits behind the ISP's firewall (no inbound port
forwarding possible). It therefore dials **out** to the jumphost and binds a
remote forward there; external clients reach the backup server through it:

```text
backup server (home, behind ISP NAT)
   -- ssh -R <JUMP_PORT>:localhost:22 jumphost@<ssh.example.com> -p 2222 -->
jumphost container   (sshd listener on container port JUMP_PORT, published 1:1)
   <-- ssh -p <JUMP_PORT> ssh-hook@<ssh.example.com>   (from anywhere)
backup server sshd   (the `ssh-hook` account lives THERE, not on the jumphost)
```

Consequences to remember:

- `JUMP_PORT` must stay **1:1** (host == container port): the `-R` bind
  port is chosen by the tunnel client against the jumphost's *container*
  port, and the publication forwards to exactly that listener.
- Nothing listens on `JUMP_PORT` while the tunnel is disconnected —
  `Connection refused` on that port is a **runtime** condition, not a
  mapping bug.
- The host key presented on `JUMP_PORT` is the **backup server's**, not
  the jumphost's.
- The tunnel client must use `-o ExitOnForwardFailure=yes` so a refused
  remote port bind terminates ssh and lets systemd reconnect; see
  *Jumphost Setup -> Client Setup* for the hardened unit.

### Fail2ban Setup (Recommended)
1. Install fail2ban:
```bash
sudo apt install fail2ban
sudo cp /etc/fail2ban/jail.conf /etc/fail2ban/jail.local
```

2. Configure fail2ban (edit `/etc/fail2ban/jail.local`):
```ini
[sshd]
enabled = true 
port    = ssh
filter = sshd[mode=aggressive]
logpath = %(sshd_log)s
backend = %(sshd_backend)s
maxretry = 3 
findtime = 3600
bantime = 1200
```

3. Enable and start fail2ban:
```bash
sudo systemctl enable fail2ban 
sudo systemctl start fail2ban
```

4. Verify fail2ban status:
```bash
systemctl status fail2ban
fail2ban-client status sshd
```

### Docker Setup
1. Install Docker and Docker Compose:
```bash
sudo apt install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

2. Add your user to the docker group (to run Docker without sudo):
```bash
sudo usermod -aG docker "$USER"
```

# Jitsi and Reverse Proxy Setup

This section describes how to set up Jitsi Meet with a reverse proxy for secure access. The setup consists of two main components:
1. Nginx reverse proxy with SSL termination
2. Jitsi Meet stack (Prosody, Jicofo, JVB, and Web interface)

## Prerequisites
- Docker and Docker Compose installed
- A domain name pointing to your server
- Ports 80 and 443 available on your server
- Environment variables, especially the paths, configured (see `env.example` files in both `proxy` and `jitsi` directories):
    - copy the example files via `cp env.example .env` and adjust the values as you need them - at least `_JITSI_DOMAIN` and the component secrets/passwords for jicofo and jvb (fill them with values generated by 'openssl rand -hex 16')
    - source them, so that the values are available in the shell via `source ./proxy/.env` and `source ./jitsi/.env`

## Directory Structure Setup

1. Create required directories for the proxy:
```bash
mkdir -p ${NGINX_DATA_DIR}/proxy 
mkdir -p ${NGINX_DATA_DIR}/config 
mkdir -p ${NGINX_DATA_DIR}/config/services-config 
mkdir -p ${NGINX_DATA_DIR}/certbot-challenges 
mkdir -p ${NGINX_DATA_DIR}/certbot-etc 
mkdir -p ${NGINX_DATA_DIR}/certbot-logs 
```

2. Copy configuration files:
```bash
cp ./proxy/nginx.conf ${NGINX_DATA_DIR}/config
cp ./proxy/ssl-params.conf ${NGINX_DATA_DIR}/config
cp ./proxy/security-headers.conf ${NGINX_DATA_DIR}/config
cp ./proxy/jitsi.conf ${NGINX_DATA_DIR}/config/services-config
cp ./proxy/status.conf ${NGINX_DATA_DIR}/config/services-config
```

3. Set proper permissions:
```bash
chmod -R 755 ${NGINX_DATA_DIR}
```
   `certbot-etc` contains the ACME account data and the certificate private
   keys and must stay readable by root only (the root-run nginx container
   mounts it read-only; the renewal script re-applies this after every
   renewal):
```bash
sudo chmod -R go-rwx ${NGINX_DATA_DIR}/certbot-etc
```

4. The proxy, Jitsi and Nextcloud require an external network:
```bash
docker network create proxy_network
docker network create jitsi_network
docker network create nextcloud_network
```

5. Create the folder for the certbot challenges:
```bash
sudo mkdir -p /var/www/certbot-challenges/
sudo chown www-data:www-data /var/www/certbot-challenges/
```

## Jitsi Setup
Jitsi has to be started first, since this will create the required network. Afterwards the reverse proxy can be started, as it connects to the then existing network.

1. Export the `NGINX_DATA_DIR`, so that it is available to the environment
```bash
export NGINX_DATA_DIR
```

2. Start Jitsi services:
```bash
./scripts/compose.sh jitsi up -d
```

## Reverse Proxy Setup

1. Enable Jitsi configuration in Nginx:
    - Edit `{$NGINX_DATA_DIR}/config/nginx.conf`
    - Uncomment or add: `include /etc/nginx/services-config/jitsi.conf;`
    - Update the Nginx config for Jitsi under `${NGINX_DATA_DIR}/config/services-config` to have the correct `server_name` (both for port 80 and 443)  

2. Start the Nginx reverse proxy:
```bash
./scripts/compose.sh proxy up -d
```

## SSL Certificate Setup

> **Note: certbot is a one-shot helper, not a long-running service.** The
> compose `certbot` service carries the profile `certbot`, so a plain
> `./scripts/compose.sh proxy up -d` skips it completely (otherwise Docker
> starts the bare default `certbot` command, which fails with `Exited (1)`).
> Invoke it **only** with explicit arguments and the profile flag:
> `./scripts/compose.sh proxy --profile certbot run --rm certbot ...`
> (initial issuance below, and `proxy/scripts/renew-certificates.sh` for
> renewal). If an old failed container from a previous bare `up` lingers,
> remove it once: `docker rm certbot_le`.

1. Obtain SSL certificate (ensure all SSL/HTTPS related code is commented out):
```bash
./scripts/compose.sh proxy --profile certbot run --rm certbot certonly \
  --webroot -w /var/www/certbot-challenges \
  -d ${_JITSI_DOMAIN} \
  --email <your-email@example.com> \
  --agree-tos --no-eff-email
```

2. Enable SSL in Jitsi configuration:
   - Edit `${NGINX_DATA_DIR}/config/services-config/jitsi.conf` and `${NGINX_DATA_DIR}/config/nginx.conf`
   - Uncomment all SSL (HTTPS) related code and update SSL certificate paths:
```nginx
ssl_certificate /etc/letsencrypt/live/<jitsi.example.com>/fullchain.pem;
ssl_certificate_key /etc/letsencrypt/live/<jitsi.example.com>/privkey.pem;
```

3. Restart the proxy:
```bash
docker restart nginx_reverse_proxy
```

## Certificate Renewal

Certificate renewal runs on the **host** through a systemd timer - no
container has access to the Docker daemon. The shipped timer calls
`proxy/scripts/renew-certificates.sh`, which:

1. renews all certificates via the one-shot certbot service
   (via `./scripts/compose.sh proxy --profile certbot run --rm certbot renew --webroot ...`;
   the profile flag matches the `profiles: ["certbot"]` guard in the compose
   file, so plain `up -d` never runs the helper without args),
2. restricts `certbot-etc` (ACME account data, private keys) to root,
3. reloads nginx gracefully (`nginx -t` first, then `nginx -s reload`) - no
   restart, so proxied sites stay available,
4. verifies every certificate is still valid for at least 21 days
   (`CERTBOT_EXPIRY_WARN_DAYS` in `proxy/.env`).

**Installation** (adjust `ExecStart` in `proxy/systemd/certbot-renew.service`
to your repository checkout path first, and make sure `NGINX_DATA_DIR` in
`proxy/.env` is an absolute path - the systemd service has no `HOME`, so
`~/...` values are rejected with an explicit error):
```bash
sudo cp proxy/systemd/certbot-renew.service proxy/systemd/certbot-renew.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now certbot-renew.timer
```

**Verification:**
```bash
systemctl list-timers certbot-renew.timer
sudo systemctl start certbot-renew.service   # manual run, e.g. right after setup
systemctl status certbot-renew.service
```

**Migration from the old sidecar:** deploying the new proxy compose file does
not automatically remove the previous `certbot-renew` sidecar -
`./scripts/compose.sh proxy up -d` only warns about orphans. Remove it explicitly,
otherwise the container keeps running with its Docker socket mount:
`docker rm -f certbot_renew` (name from
`${CERTBOT_RENEW_CONTAINER_NAME:-certbot_renew}`), or run
`./scripts/compose.sh proxy up -d --remove-orphans`.

**Stale one-shot leftovers:** before the profile guard, a bare
`docker compose up -d` on the proxy stack started certbot without arguments
and left a failed `certbot_le` (`Exited (1)`) behind. Remove that stale
container once with `docker rm certbot_le`; from now on plain `up -d` skips
the profiled certbot service.

If Docker was deliberately stopped (maintenance, post-incident), the
scheduled renewal **fails loudly** (`Requisite=docker.service`: the unit
refuses to start and shows up in `systemctl --failed`) instead of silently
starting the daemon - and with it every `restart:` container - on its own.

**Alerts:** renewal failures, failed reloads and certificates that still
expire within the warning threshold make the service fail with an explicit
`ERROR:` line in the journal (`journalctl -u certbot-renew.service`) and
mark the unit failed (`systemctl --failed`). With a local MTA installed
(`sendmail` in the search path) the script additionally mails the alert to
`root` - install one (and route root mail to a human) if nobody monitors
`systemctl --failed` regularly. Without an MTA, the journal and failed unit
are the only notification channels.

## User Management

To add users to Jitsi:
```bash
 docker exec -it jitsi_prosody prosodyctl --config /config/prosody.cfg.lua register '<username>' '<jitsi_domain>' '<password>'
```
which starts with a space, since prepending the command with a space (usually) keeps it out of the shell history.
Replace the quoted placeholders; if the password contains spaces, keep the quotation marks around it.

## Verification

1. Check that the Jitsi and reverse proxy containers are up and running:
```bash
docker ps -a
```
Alternatively, check the respective containers via:
```bash
./scripts/compose.sh jitsi ps
```

2. Test the setup:
   - Visit `https://<jitsi.example.com>`
   - Create and join a new meeting
   - Test audio/video functionality
   - Verify SSL certificate
   - Join the meeting from a second device or browser to verify that it works also for multiple people

## Troubleshooting

If your docker containers are restarting that usually means something is wrong with their config.
Errors can include:
- the SSL part is not commented out while not having a certificate yet
- a variable is used in the nginx config

1. Check logs:
```bash
docker logs -t --tail 100 jitsi_jvb
```
where -t adds timestamps and --tail 100 shows only the last 100 logs.

2. Common issues:
   - If SSL doesn't work, ensure ports 80 and 443 are open
   - If meetings don't connect, check JVB or Prosody logs
   - If authentication fails, verify Prosody configuration

## Updating Jitsi and the Jitsi configuration

In case you want to update to a newer version of Jitsi, simply run
```bash
./scripts/compose.sh jitsi up -d
```
from the repository root.
For changing the configuration, e.g. allowing guests, change the .env file, source it and then run the wrapper again like for the update.
For disabling for example the tile enlargement, go to the `${NGINX_DATA_DIR}/config/services-config/web` folder, open the config file via, e.g., `sudo vim config.js`, add (under video configuration) the line `config.disableTileEnlargement = false;` and restart the jitsi web container via `docker restart jitsi-web`. 

# WordPress Setup

This section describes how to set up WordPress with MariaDB using Docker Compose. The setup includes:
- WordPress application container
- MariaDB database container
- Integration with the reverse proxy
- Resource limits and health monitoring

## Prerequisites
- Docker and Docker Compose installed
- Reverse proxy configured (see previous sections)
- Environment variables configured (see `wordpress/env.example`)

## Directory Structure Setup

1. Create required directories:
```bash
mkdir -p ${NGINX_DATA_DIR}/wordpress/html
mkdir -p ${NGINX_DATA_DIR}/wordpress/db
chmod -R 755 ${NGINX_DATA_DIR}/wordpress
```

## Configuration

1. Set up environment variables:
   - Copy `wordpress/env.example` to `wordpress/.env`
   - Update the following values:
     - `DB_NAME`: Your WordPress database name
     - `DB_USER`: Database user
     - `DB_PASSWORD`: Secure database password
     - `ROOT_PASSWORD`: Secure MariaDB root password
     - `WP_TABLE_PREFIX`: Optional table prefix (default: wp_)
     - Resource limits (optional):
       - `WORDPRESS_MEM_LIM`: Memory limit for WordPress (default: 1G)
       - `WORDPRESS_CPU_LIM`: CPU limit for WordPress (default: 0.5)
       - `WORDPRESS_DB_MEM_LIM`: Memory limit for database (default: 2G)
       - `WORDPRESS_DB_CPU_LIM`: CPU limit for database (default: 0.5)

## Deployment

1. Start WordPress services:
```bash
./scripts/compose.sh wordpress up -d
```

2. Verify the deployment:
```bash
./scripts/compose.sh wordpress ps
```

## SSL Configuration

1. Obtain SSL certificate:
```bash
./scripts/compose.sh proxy --profile certbot run --rm certbot certonly -v \
  --webroot -w /var/www/certbot-challenges \
  -d <wordpress.example.com> \
  --email <your-email@example.com> \
  --agree-tos --no-eff-email
```

2. Enable SSL in WordPress configuration:
   - Edit `${NGINX_DATA_DIR}/config/services-config/wordpress.conf`
   - Uncomment and update SSL certificate paths:
```nginx
ssl_certificate /etc/letsencrypt/live/<wordpress.example.com>/fullchain.pem;
ssl_certificate_key /etc/letsencrypt/live/<wordpress.example.com>/privkey.pem;
```

3. Restart the proxy:
```bash
docker restart nginx_reverse_proxy
```

## Initial Setup

1. Access WordPress:
   - Visit `https://wordpress.example.com`
   - Follow the WordPress installation wizard
   - Choose your language
   - Create an admin account
   - Complete the installation

2. Post-installation:
   - Install and configure essential plugins
   - Set up your theme
   - Configure permalinks

> **Note**: The WordPress container is automatically updated by Watchtower when new versions are available. No manual update is required. MariaDB is pinned to a major series (`MARIADB_VERSION`, currently `13.1`): Watchtower still applies patch-level updates automatically, but MariaDB major upgrades are performed manually with a verified database backup.

## Maintenance

1. Database backup:

   Run the backup script from the `wordpress` folder (optionally set `BACKUP_DIR` to choose where the backup is written, default: current directory):
```bash
./backup_db.sh
```

   The script creates a logical dump with `mariadb-dump` (`--single-transaction --quick --routines --triggers --events`, i.e. a consistent InnoDB snapshot without table locks, including routines, triggers and events) and writes it with mode 600 to `wordpress_db_backup_<timestamp>.sql`. The backup is only kept if `mariadb-dump` succeeded **and** the dump ends with mariadb-dump's `Dump completed on ...` footer; failed or interrupted dumps are deleted and the script exits non-zero.

   Credentials never appear in shell history or the process list: `docker exec` inherits the container environment, so the script reads the root password from the container's own `MYSQL_ROOT_PASSWORD` variable (`ROOT_PASSWORD` from `wordpress/.env`) into a protected defaults file (`umask 077`) inside the `wordpress_db` container, passes it to `mariadb-dump` via `--defaults-extra-file` and deletes it afterwards.

   Verify a backup before you rely on it by restoring it into a throwaway database: create one first (`CREATE DATABASE restore_test;` via the same `mariadb --defaults-extra-file=... -e` call shown above), import the dump with `"$MYSQL_DATABASE"` replaced by the throwaway name, check a few application tables and rows, then drop the throwaway database again.

2. Restore from backup:

   Restoring drops and recreates all tables of the database (`DB_NAME`), replacing its current content. Verify the dump first (`tail -n 1 <backup>` must end with the `-- Dump completed on ...` marker) and run the following commands as one block:
```bash
# Create a protected credentials file inside the container (same mechanism as the backup).
docker exec -i wordpress_db sh <<'EOF'
umask 077
set -C
case "$MYSQL_ROOT_PASSWORD" in *\"*|*\\*)
  echo "ERROR: ROOT_PASSWORD must not contain a double quote or backslash" >&2
  exit 78
esac
printf '[client]\nuser=root\npassword="%s"\n' "$MYSQL_ROOT_PASSWORD" > /var/tmp/restore.cnf
EOF

# Import the dump into the database configured for the container (DB_NAME)
# and always remove the credentials file afterwards.
if docker exec -i wordpress_db sh -c 'exec mariadb --defaults-extra-file=/var/tmp/restore.cnf "$MYSQL_DATABASE"' < wordpress_db_backup_YYYY-MM-DD_HHMMSS.sql; then
  docker exec wordpress_db rm -f /var/tmp/restore.cnf
  echo "Restore OK"
else
  docker exec wordpress_db rm -f /var/tmp/restore.cnf
  echo "ERROR: restore failed" >&2
fi
```

## Troubleshooting

1. Check container logs:
```bash
./scripts/compose.sh wordpress logs
```

2. Common issues:
   - If WordPress can't connect to the database, verify environment variables
   - If SSL doesn't work, check certificate paths and permissions
   - If updates fail, check disk space and permissions

# Nextcloud Setup

This section describes how to set up Nextcloud with MariaDB, Redis, and fail2ban using Docker Compose. The setup includes:
- Nextcloud application container
- MariaDB database container
- Redis for caching
- Cron job container for background tasks
- fail2ban for security
- Integration with the reverse proxy

## Prerequisites
- Docker and Docker Compose installed
- Docker host sysctl for Redis: persist `vm.overcommit_memory = 1` (e.g. `/etc/sysctl.d/99-redis.conf`, then `sysctl --system`) - without it redis logs a `WARNING Memory overcommit must be enabled!` on every start and an RDB background save can fail under memory pressure
- Reverse proxy configured:
    - Copy the nextcloud.conf from the proxy folder to `${NGINX_DATA_DIR}/config/services-config`
    - Make it executable: `chmod 755 ${NGINX_DATA_DIR}/config/services-config/nextcloud.conf`
    - Adjust it to point to the correct domain (for all occurances in both port 80 and 443)
    - Uncomment the include command for the new nextcloud configuration in the nginx.conf
    - Restart the reverse proxy to use the new configuration: `docker restart nginx_reverse_proxy`
- Environment variables configured (see `nextcloud/env.example`)
    - In the nextcloud folder copy the env.example file: `cp env.example .env`
    - Set at least:
        - `NEXTCLOUD_DATA_DIR`: location for nextcloud data
        - `DB_PASSWORD`: MariaDB database password
        - `ROOT_PASSWORD`: MariaDB root password
        - `REDIS_PASSWORD`
    - Other relevant settings include:
        - `NEXTCLOUD_VERSION`: Nextcloud version (default: latest) - pin to the major series you run (e.g. `31`), so Watchtower only applies in-series updates; bump the major manually, one at a time
        - `MARIADB_VERSION`: MariaDB major-series pin (default: 11.4, the LTS series of the reference deployment) - Watchtower still applies patch-level updates, major upgrades are manual
        - `REDIS_VERSION`: Redis major-series pin including the image variant (default: `8.12-alpine`) - Watchtower still applies patch-level updates, major upgrades are manual
        - `DB_NAME`: Database name
        - `DB_USER`: Database user
        - `PHP_UPLOAD_LIMIT`: Maximum upload size (default: 16GB)
        - `TIMEZONE`: Your timezone
        - `PUID` and `PGID`: User/Group IDs for file permissions (should be the result of `id <user>`, usually 1000:1000)
- Watchtower installed (for automatic updates), but can be also done after the nextcloud setup

## Directory Structure Setup

1. Create required directories:
```bash
mkdir -p ${LOCAL_NEXTCLOUD_DATA_DIR}/app
mkdir -p ${LOCAL_NEXTCLOUD_DATA_DIR}/db
mkdir -p ${LOCAL_NEXTCLOUD_DATA_DIR}/redis
mkdir -p ${LOCAL_NEXTCLOUD_DATA_DIR}/fail2ban/jail.d
mkdir -p ${LOCAL_NEXTCLOUD_DATA_DIR}/fail2ban/filter.d
mkdir -p ${LOCAL_NEXTCLOUD_DATA_DIR}/fail2ban/action.d
mkdir -p ${LOCAL_NEXTCLOUD_DATA_DIR}/fail2ban/db
chmod -R 755 ${LOCAL_NEXTCLOUD_DATA_DIR}
```

2. Copy fail2ban configuration files from the nextcloud directory:
```bash
cp nextcloud-jail.d.conf ${LOCAL_NEXTCLOUD_DATA_DIR}/fail2ban/jail.d/nextcloud.conf
cp nextcloud-filter.d.conf ${LOCAL_NEXTCLOUD_DATA_DIR}/fail2ban/filter.d/nextcloud.conf
cp iptables-multiport-docker.conf ${LOCAL_NEXTCLOUD_DATA_DIR}/fail2ban/action.d/
```

## Deployment

1. Start Nextcloud services from the repository root:
```bash
./scripts/compose.sh nextcloud up -d
```
The wrapper always passes `nextcloud/docker-compose.nextcloud.yml` **and** the required local overlay `nextcloud/docker-compose.nextcloud.local.yml` (see *Local compose overlays* below), and fails safe if the overlay file is missing.

2. Verify the deployment:
```bash
./scripts/compose.sh nextcloud ps
```

### Local compose overlays (`*.local.yml`)

Machine-specific compose fragments live in a `*.local.yml` file next to the stack compose file (e.g. `nextcloud/docker-compose.nextcloud.local.yml`). By design:

- They are **gitignored** (`.gitignore`) and **skipped by the test suite** (`tests/conftest.py`): like the `.env` files they are host-local state that exists only on the machine that needs them.
- Docker Compose **never auto-loads** a custom-named file — an overlay only takes effect when passed explicitly as an additional `-f`. This applies to every subcommand (`up`, `config`, `pull`, …), so always use the same file set.
- Running `up -d` without the overlay file recreates the stack **without** the overlay's volumes and overrides, silently. `scripts/compose.sh` prevents this by owning the file set for every Nextcloud invocation and aborting when `nextcloud/docker-compose.nextcloud.local.yml` is missing. Validate the combined configuration with:
```bash
./scripts/compose.sh nextcloud config --quiet
```

Production example — the reference deployment mounts a Hetzner Storage Box (read-write, used as Nextcloud external storage) into the app and cron containers via `nextcloud/docker-compose.nextcloud.local.yml`:
```yaml
services:
  nextcloud_app:
    volumes:
      - /mnt/<host-storage-mount>:/data/storage-box
  nextcloud_cron:
    volumes:
      - /mnt/<host-storage-mount>:/data/storage-box
```

## SSL Configuration

1. Obtain SSL certificate:
```bash
./scripts/compose.sh proxy --profile certbot run --rm certbot certonly -v \
  --webroot -w /var/www/certbot-challenges \
  -d <nextcloud.example.com> \
  --email <your-email@example.com> \
  --agree-tos --no-eff-email
```

2. Uncomment the SSL/HTTPS part in the Nextcloud configuration:
    - In `${NGINX_DATA_DIR}/config/services-config/nextcloud.conf`
    - Update the SSL certificate paths (if not done before):
```nginx
ssl_certificate /etc/letsencrypt/live/<nextcloud.example.com>/fullchain.pem;
ssl_certificate_key /etc/letsencrypt/live/<nextcloud.example.com>/privkey.pem;
```

3. Restart the proxy:
```bash
docker restart nginx_reverse_proxy
```

## Initial Setup
1. Access Nextcloud:
    - Visit `https://<nextcloud.example.com>`
    - Create an admin account (chose a name and password for it)
        - Select the MariaDB option for the database and enter the database password
        - All other fields should be correctly prefilled

2. Nextcloud settings:
    - Log in with the admin account to complete the initial setup, e.g.:
        - Clean up the initial files
        - Add under 'Personal Settings' an email address and set the 'Locale'
        - Add the desired apps (under the user menu in the top right corner -> Apps), e.g.
            - Calendar
            - Contacts
            - Deck
            - Nextcloud Office
            - Forms
            - disable Recommendations
    - Adjust the nextcloud config:
        - Set correct logfile path, default phone region, configure the trusted proxies, maintenance window and email configuration by
            - Open the config under `${LOCAL_NEXTCLOUD_DATA_DIR}/html/config` with the correct user:
              `sudo -u www-data vim config.php`
            - Add to the config
              ```
  # User config
  'logfile' => '/var/www/html/data/nextcloud.log',
  'default_phone_region' => '<your region, e.g. DE>',
  'forwarded_for_headers' => ['HTTP_X_FORWARDED_FOR'],
  'trusted_proxies' => ['<reverse_proxy_ip_address_in_the_nextcloud_docker_network>'],
  'overwritehost' => '<nextcloud.example.com>',
  'overwriteprotocol' => 'https',
  'overwritewebroot' => '',
  'maintenance_window_start' => <start time for maintenance window in UTC, e.g. 1>,
              ```
              You can find out the IP address of the reverse proxy by looking at the nextcloud docker network via `docker network inspect nextcloud_network`. The `trusted_proxies` entry could be for example `'172.22.0.2'`
    - Set up email server via the `Administration Settings / Basic Settings` after logging in to your nextcloud instance.
    - Under 'Administration Settings' go to 'Overview' (on the left side) and check/fix the 'Security & setup warnings'

> **Note**: The Nextcloud containers are automatically updated by Watchtower when new versions are available. No manual update is required. MariaDB is pinned to a major series (`MARIADB_VERSION`, currently `11.4`, an LTS series) and Redis to `8.12-alpine` (`REDIS_VERSION`): Watchtower still applies patch-level updates automatically, but major upgrades are performed manually with a verified database backup.

## Maintenance

1. Nextcloud Updates:
    > **Note**: While Watchtower handles container updates, Nextcloud apps and core updates need to be managed separately.

    ```bash
    # Update all Nextcloud apps
    docker exec -u www-data nextcloud_app php occ app:update --all --no-interaction

    # Update Nextcloud core (if not using 'latest' tag)
    docker exec -u www-data nextcloud_app php occ upgrade --no-interaction
    ```

2. Database maintenance:
    ```bash
    # Add missing indices
    docker exec nextcloud_app php occ db:add-missing-indices

    # Check database integrity
    docker exec nextcloud_app php occ integrity:check-core -n -v

    # Repair if needed
    docker exec nextcloud_app php occ maintenance:repair --include-expensive
    ```

3. File system maintenance:
    ```bash
    # Clean up file cache
    docker exec nextcloud_app php occ files:cleanup

    # Scan for new files
    docker exec nextcloud_app php occ files:scan --all
    ``` 

4. Database backup:

    Run the backup script from the `nextcloud` folder (optionally set `BACKUP_DIR` to choose where the backup is written, default: current directory):
    ```bash
    ./backup_db.sh
    ```

    The script uses the same dump mode and credential handling as the WordPress backup (`mariadb-dump --single-transaction --quick --routines --triggers --events`, protected defaults file created inside the `nextcloud_db` container from its own environment - the root password never appears in shell history or the process list, see "WordPress Setup" -> "Maintenance").

    In addition, it puts Nextcloud into maintenance mode for the duration of the dump so no session writes to the database mid-backup. An EXIT trap guarantees maintenance mode is switched off again afterwards - also when the dump fails or the script is interrupted (Ctrl-C/SIGTERM). Only if maintenance mode was already enabled before the backup does the script leave it enabled. (If the script is killed with SIGKILL, the trap cannot run; disable maintenance mode manually: `docker exec -u www-data nextcloud_app php occ maintenance:mode --off`.)

    The backup is only kept if `mariadb-dump` succeeded **and** the dump ends with mariadb-dump's `Dump completed on ...` footer; failed or interrupted dumps are deleted and the script exits non-zero.

5. Restore from backup:

    Restoring drops and recreates all tables of the database (`DB_NAME`), replacing its current content. Verify the dump first (`tail -n 1 <backup>` must end with the `-- Dump completed on ...` marker), put Nextcloud into maintenance mode for the duration of the restore, then run the following commands as one block:
    ```bash
    # Block logins and writes during the restore.
    docker exec -u www-data nextcloud_app php occ maintenance:mode --on

    # Create a protected credentials file inside the container (same mechanism as the backup).
    docker exec -i nextcloud_db sh <<'EOF'
    umask 077
    set -C
    case "$MYSQL_ROOT_PASSWORD" in *\"*|*\\*)
      echo "ERROR: ROOT_PASSWORD must not contain a double quote or backslash" >&2
      exit 78
    esac
    printf '[client]\nuser=root\npassword="%s"\n' "$MYSQL_ROOT_PASSWORD" > /var/tmp/restore.cnf
    EOF

    # Import the dump into the database configured for the container (DB_NAME).
    # The credentials file is removed in both cases; Nextcloud only goes back
    # online after a successful restore. If the import fails, Nextcloud stays
    # in maintenance mode so no client works against a half-restored database
    # - investigate, re-run the import (or restore another backup) and only
    # then disable it manually:
    #   docker exec -u www-data nextcloud_app php occ maintenance:mode --off
    if docker exec -i nextcloud_db sh -c 'exec mariadb --defaults-extra-file=/var/tmp/restore.cnf "$MYSQL_DATABASE"' < nextcloud_db_backup_YYYY-MM-DD_HHMMSS.sql; then
      docker exec nextcloud_db rm -f /var/tmp/restore.cnf
      docker exec -u www-data nextcloud_app php occ maintenance:mode --off
      echo "Restore OK"
    else
      docker exec nextcloud_db rm -f /var/tmp/restore.cnf
      echo "ERROR: restore failed - Nextcloud remains in maintenance mode (see above)" >&2
    fi
    ```

## Security

1. Check fail2ban status:
    ```bash
    docker exec nextcloud_fail2ban fail2ban-client status nextcloud
    ```

2. Unban an IP if needed:
    ```bash
    ip_address="203.0.113.7"   # the IP to unban
    docker exec nextcloud_fail2ban fail2ban-client set nextcloud unbanip "$ip_address"
    ```

## Troubleshooting

1. Check container logs:
    ```bash
    ./scripts/compose.sh nextcloud logs
    ```

2. Common issues:
   - If Nextcloud can't connect to the database, verify environment variables
   - If SSL doesn't work, check certificate paths and permissions
   - If background jobs fail, check cron container logs
   - If Redis connection fails, verify Redis password
   - If database access fails, ensure proper permissions (uses the same protected credentials file as the backup, so the root password never appears on the command line or in shell history):
     ```bash
     docker exec -i nextcloud_db sh <<'EOF'
     umask 077
     set -C
     case "$MYSQL_ROOT_PASSWORD" in *\"*|*\\*)
       echo "ERROR: ROOT_PASSWORD must not contain a double quote or backslash" >&2
       exit 78
     esac
     printf '[client]\nuser=root\npassword="%s"\n' "$MYSQL_ROOT_PASSWORD" > /var/tmp/admin.cnf
     mariadb --defaults-extra-file=/var/tmp/admin.cnf \
       -e "GRANT ALL PRIVILEGES ON \`$MYSQL_DATABASE\`.* TO '$MYSQL_USER'@'%'; FLUSH PRIVILEGES;"
     rm -f /var/tmp/admin.cnf
     EOF
     ```

## Migration Notes

When moving a Nextcloud instance, the following files/directories contain the important information:
    - config.php (usually under /var/www/nextlcloud/config or similar)   
    - mysql database
    - `data/`
    - `apps/`
    - `themes/`

## Improving Performance
For large systems with many files (more than 100k), it can be reasonable to improve the nextcloud performance. 
Place the `nextcloud-tuning.cnf` at `${LOCAL_NEXTCLOUD_DATA_DIR}/db-conf` and the `nextcloud.cfg` at your clients (!) config at `.config/Nextcloud/nextcloud.cfg`.


# Collabora (Nextcloud Office) Setup

Collabora Online provides document editing for Nextcloud through the
`richdocuments` app (WOPI). The `collabora` service is part of the Nextcloud
stack (`nextcloud/docker-compose.nextcloud.yml`): `collabora/code` listens on
port `9980` only inside `proxy_network` (no host port publication), with
`ssl.enable=false` / `ssl.termination=true` and `domain=${NEXTCLOUD_DOMAIN}`.

## Prerequisites

- Nextcloud setup from this README is running and reachable via its domain
  (see *Nextcloud Setup*).
- DNS record for `office.<your-domain>` points to the server.
- The reverse proxy is running and its `nginx.conf` copies are in
  `${NGINX_DATA_DIR}/config`.

## Configuration

1. In `nextcloud/.env`, set the domain without protocol:
   ```bash
   NEXTCLOUD_DOMAIN=nextcloud.example.com
   ```
   It must match the `server_name` in `proxy/nextcloud.conf`; coolwsd uses it
   as the allowed WOPI origin (`domain`). No additional env var is needed for
   the office hostname in the compose file.
2. Deploy the Nextcloud stack with the wrapper (the service comes up with the
   rest of the stack):
   ```bash
   ./scripts/compose.sh nextcloud up -d
   ./scripts/compose.sh nextcloud ps   # collabora should be Up/healthy
   ```
3. Copy the office vhost into the proxy config directory and edit it - do NOT
   enable the include yet (the HTTPS server references its certificate, so
   enabling it before the certificate exists breaks every nginx config load
   and would crash-loop the proxy on a container recreate):
   ```bash
   cp ./proxy/collabora.conf ${NGINX_DATA_DIR}/config/services-config/
   ```
   - Edit `${NGINX_DATA_DIR}/config/services-config/collabora.conf` and
     replace every `office.<your-domain>` with your office hostname (HTTP and
     HTTPS server blocks, certificate paths).
   - The vhost proxies all Collabora paths to the dynamically resolved
     `collabora:9980` upstream over WebSocket-capable HTTP/1.1 with generous
     timeouts; TLS terminates at nginx (certificate for `office.<your-domain>`).
4. Issue the certificate for the office hostname first (same pattern as the
   other vhosts, with the profile-guarded one-shot certbot helper; the webroot
   challenge is served by the already-active default HTTP server, so the
   office vhost does not need to be included yet):
   ```bash
   ./scripts/compose.sh proxy --profile certbot run --rm certbot certonly \
     --webroot -w /var/www/certbot-challenges \
     -d office.<your-domain> \
     --email <your-email@example.com> \
     --agree-tos --no-eff-email
   ```
5. Only now enable the vhost and apply the config:
   - In `${NGINX_DATA_DIR}/config/nginx.conf`, uncomment/add:
     `include /etc/nginx/services-config/collabora.conf;`
   ```bash
   docker exec nginx_reverse_proxy nginx -t
   docker exec nginx_reverse_proxy nginx -s reload
   ```

## Nextcloud Office (richdocuments) wiring

1. Install and enable the Nextcloud Office app (`richdocuments`):
   ```bash
   docker exec -u www-data nextcloud_app php occ app:install richdocuments
   docker exec -u www-data nextcloud_app php occ app:enable richdocuments
   ```
2. Point richdocuments at the browser-reachable Collabora endpoint:
   ```bash
   docker exec -u www-data nextcloud_app php occ config:app:set richdocuments wopi_url \
     --value="https://office.<your-domain>"
   ```
   (This is the same setting as *Administration Settings -> Office ->
   Collabora Online server URL*.)
3. Allow the office host as frame ancestor so the editor can be embedded in
   the Nextcloud UI, and make sure Nextcloud's public URL is set:
   ```bash
   docker exec -u www-data nextcloud_app php occ config:system:set allowed_frame_ancestors \
     --value='["https://office.<your-domain>"]' --type=json
   docker exec -u www-data nextcloud_app php occ config:system:set overwrite.cli.url \
     --value="https://<nextcloud.example.com>"
   ```
   If Nextcloud still reports a connection warning, verify
   `trusted_proxies`/`overwriteprotocol` from *Nextcloud Setup* and that the
   `collabora` container is on `proxy_network`.

## Verification

1. Check the proxy config and container health:
   ```bash
   docker exec nginx_reverse_proxy nginx -t
   ./scripts/compose.sh nextcloud ps
   docker exec nginx_reverse_proxy curl -fsS https://office.<your-domain>/hosting/capabilities
   ```
   The last command should return a JSON capabilities document from coolwsd
   (run with `-k` only while testing a self-signed certificate).
2. In Nextcloud, open an existing/new document (`.odt`, `.docx`, `.xlsx`) or
   **Files -> + -> New document**. The test document must open in the
   embedded Collabora editor, allow typing, and save back to Nextcloud.
3. Troubleshooting: check `docker logs collabora` and
   `/var/log/nginx/collabora_error.log` in the nginx container; a
   `richdocuments` "Could not establish connection" error usually means
   `wopi_url` is not the browser-reachable HTTPS office URL or the proxy
   vhost/certificate is not active.

# Watchtower Setup

Watchtower automatically updates your Docker containers when new versions are available. It's particularly useful for keeping your services up-to-date with security patches and new features.

## Features
- Automatic container updates
- Configurable update schedule
- Rolling restarts to minimize downtime
- Automatic cleanup of old images
- Email notifications when a run updated or failed containers
- Self-updating Watchtower with an independent Grafana liveness watchdog
- Logging integration with Loki
- Docker API access restricted to the endpoints Watchtower needs through a socket proxy

## Prerequisites
- Docker and Docker Compose installed
- Docker socket accessible (mounted read-only into the socket proxy only, not into Watchtower)
- Environment variables configured (see `watchtower/env.example`)

## Configuration

1. Set up environment variables:
   - Go into the `watchtower` directory, copy `env.example` to `.env` and source it `source .env`
   - Configure the following values by changing them in the `.env`:
     - `WATCHTOWER_VERSION`: Watchtower version (default: latest)
     - `RESTART_POLICY`: Container restart policy (default: unless-stopped)
     - `SCHEDULE`: Six-field cron expression for update checks, seconds first (default: 10 13 * * * * — hourly at HH:13:10, so image security fixes are applied quickly)
     - (`TIMEZONE`: Your timezone (default: Europe/Berlin))
     - (`WATCHTOWER_CLEANUP`: Remove old images (default: true))
     - (`WATCHTOWER_ROLLING_RESTART`: Enable rolling restarts (default: true))
2. Configure update notifications (email, see `watchtower/env.example`):
   - `WATCHTOWER_NOTIFICATION_URL`: shoutrrr SMTP URL, e.g. `smtp://<user>:<password>@<host>:587/?from=<from>&to=<recipient>` - STARTTLS is the default on port 587; percent-encode special characters in user and password (`@` as `%40`); the value may alternatively be a path to a file containing the URL. Leave it empty to disable notifications.
   - `WATCHTOWER_NOTIFICATION_REPORT`: send the session report as the notification; by default it is mailed after every run, no-op runs included
   - `WATCHTOWER_NOTIFICATION_REPORT_SKIP_UNCHANGED`: suppress the session report for runs in which no container needs a notification, so no-op runs stay silent and mail arrives only when a run updated or failed containers
   - `WATCHTOWER_NOTIFICATIONS_DELAY`: seconds between notifications when multiple containers are updated at once
   - `WATCHTOWER_NO_STARTUP_MESSAGE`: suppress the "started" message sent on every container start, so mail arrives only for updated/failed runs; unset it temporarily to use the startup mail as a delivery-path smoke test

### Watchtower's own update policy

**Decision: Watchtower updates itself.** The `watchtower` service intentionally
has no `com.centurylinklabs.watchtower.enable=false` label. It is updated in
the same hourly HH:13:10 window as the other containers.

Why:
- The updater is security-relevant infrastructure too; keeping it
  self-updating gives it the same fast security-fix path as nginx et al.
- Pinning it would move yet another image to a manual update routine and let
  the updater itself drift behind upstream fixes.
- A self-update briefly recreates the Watchtower container, but does not
  touch the socket proxy, so no other container is left without API access.

Trade-off: if a self-update breaks Watchtower itself, *all* update automation
stops and Watchtower's own failure notifications (the `WATCHTOWER_NOTIFICATION_*`
shoutrrr/SMTP path) stop with it. The socket proxy remains deliberately
excluded from updates (`com.centurylinklabs.watchtower.enable=false`) because
the non-rolling update flow stops stale containers first, which would cut
Watchtower's own API connection; update the proxy manually via
`./scripts/compose.sh watchtower pull && ./scripts/compose.sh watchtower up -d`.
The silent self-update failure mode is covered by the separate watchdog below.

### Liveness watchdog (independent of Watchtower)

Grafana evaluates provisioned alert rules that never call Watchtower and
deliver mail through its own `GF_SMTP_*` transport, so a broken self-update
cannot silence the alert. The rules live in
`monitoring/grafana/provisioning/alerting/watchtower-watchdog.yml` and use the
provisioning and `email-alerts` contact point from issue #82:

1. **`watchtower-no-successful-run`** (Loki): fires when no Watchtower session
   completion line (`Update session completed` for the `nickfedor/watchtower`
   fork, `Session done` for legacy v1) appears in the last **2 hours** (the
   hourly HH:13:10 window plus about one hour tolerance). A running-but-silent
   Watchtower (crash loop, failed self-update, broken socket-proxy access)
   therefore pages instead of failing silently.
2. **`watchtower-container-missing`** (Prometheus/cAdvisor): fires when
   `container_last_seen{name="watchtower"}` is older than **90 minutes**
   (hourly interval plus 30 minutes tolerance). It is a secondary signal:
   when cAdvisor has no Docker API access and emits raw cgroup metrics without
   Docker names (the repo masks `/run`), the series is absent and this rule
   stays silent (`noDataState: OK`); the Loki rule above remains the primary
   detector in that case.

The watchdog is delivered as part of the monitoring stack; deploy/prerequisites
(the Loki logging driver, provisioned datasources/contact point and SMTP
credentials) are documented in *Monitoring*. After copying the provisioning
files, `./scripts/compose.sh monitoring up -d` (or a Grafana restart) loads the
rules. Verify in Grafana under *Alerting -> Alert rules* (folder
`Infrastructure`) and check the queries in Explore:
`sum(count_over_time({service="watchtower"} |~ "Update session completed|Session done" [2h]))`
must be `>= 1` after the next hourly run, and
`time() - max(container_last_seen{name="watchtower"})` must be small. If your
cAdvisor deployment does not expose Docker container names because `/run` is
masked (see `docs/UPDATE_RUNBOOK.md`), the Prometheus rule has no series and
stays silent; the Loki rule still detects missed runs. For an end-to-end check, use the Grafana
contact-point test notification and, if a live trigger is acceptable, stop
`watchtower` briefly outside the update window and confirm the alert mail
arrives before starting it again.

## Deployment

1. Start Watchtower:
```bash
./scripts/compose.sh watchtower up -d
```

2. Verify the deployment:
```bash
./scripts/compose.sh watchtower ps
```

## How It Works

1. **Update Process**:
   - Watchtower checks for new images at the scheduled time
   - If updates are found, it pulls the new images
   - Stops the old containers
   - Starts new containers with the same configuration
   - Removes old images if cleanup is enabled

2. **Container Selection**:
   - Watchtower updates all running containers by default
   - Containers with specific version tags (e.g., `stable`, `v1.0.0`) are also updated
   - Pinned major-series tags (e.g. `mariadb:13.1`) still receive patch-level updates automatically; bumping the major series is a deliberate, manual change
   - To prevent updates, add the `--no-update` label to containers
   - To prevent restarts, add the `--no-restart` label to containers
   - Stopped containers are not updated

3. **Docker Access (socket proxy)**:
   - Watchtower itself does not mount the Docker socket
   - It connects to the daemon through the `socket-proxy` service (`DOCKER_HOST=tcp://socket-proxy:2375`) over the internal compose network
   - The proxy is the only container holding the socket (read-only mount) and publishes no ports
   - The proxy whitelists only the API sections Watchtower needs: containers (list/inspect/create/rename/remove), start/stop/kill, images (pull/inspect/remove) and network connect/disconnect for recreating multi-network containers
   - Everything else (exec, build, swarm, secrets, auth, volumes, ...) is denied by the proxy
   - The proxy itself is excluded from Watchtower updates (`com.centurylinklabs.watchtower.enable=false`): stopping it mid-run would abort the update session. Update it manually via `./scripts/compose.sh watchtower pull && ./scripts/compose.sh watchtower up -d`
   - **Residual risk (deliberate trade-off):** the proxy restricts which API *sections* are reachable, not which *actions* run inside them - with write access enabled (container create/remove, start/stop, image pull), a compromised Watchtower container can still create and start arbitrary containers, including privileged ones. The network isolation (no published ports, proxy network shared with Watchtower only) limits the blast radius; the strict alternative would be monitor-only mode (notifications without applying updates).

4. **Rolling Restarts**:
   - When enabled, containers are updated one at a time
   - Helps maintain service availability during updates
   - Particularly useful for multi-container applications

## Check Logs

```bash
./scripts/compose.sh watchtower logs
```
or
```bash
docker logs watchtower
```

## Troubleshooting

1. Common issues:
   - If updates aren't happening, check the schedule
   - If containers aren't being updated, verify the image tag still receives upstream pushes - Watchtower also picks up digest changes on pinned tags such as `13.1`
   - If cleanup isn't working, check disk space
   - If updates fail with `403 Forbidden`, the socket proxy is blocking an API section; check whether a feature needs an additional whitelist entry in `watchtower/docker-compose.watchtower.yml`
   - If rolling restarts fail, check container dependencies

2. Manual update trigger:
```bash
./scripts/compose.sh watchtower run --rm watchtower --run-once
```

# Database Backups and Recovery

Verified MariaDB dumps for Nextcloud and WordPress run on the **host** via
`backup/backup-databases.timer` at **HH:05:00 every hour** — 8m10s before the
Watchtower update window (six-field schedule `10 13 * * * *` = hourly at
HH:13:10, see `watchtower/env.example`). The host-side systemd job was chosen
over a compose sidecar because it reuses the existing verified
`nextcloud/backup_db.sh` / `wordpress/backup_db.sh` scripts (container-internal
protected credentials file, Nextcloud maintenance mode, dump footer check)
without giving a container Docker daemon access or placing DB credentials on
the host. `backup/backup-databases.timer` has no random delay so a run cannot
drift into the update window, and `Persistent=false` prevents a missed run
from firing right after boot.

Each run (`backup/backup-databases.sh`):

1. takes `flock` on `$BACKUP_DIR/.backup-databases.lock` and refuses to
   overlap another active run;
2. dumps both databases through the existing backup scripts into the staging
   directory (default: `<repo>/db_backup`, gitignored; override with
   `BACKUP_DIR`, e.g. `Environment=BACKUP_DIR=/var/backups/db_backup` in the
   service). This is the directory the pull-based off-site backup collects
   (#27);
3. gzips each dump (mode 600) to a temporary `.part` file, verifies it with
   `gzip -t`, checks that the decompressed stream contains `CREATE TABLE`
   schema information and ends with the `-- Dump completed on ...` marker,
   then atomically publishes `<stack>_db_backup_<timestamp>.sql.gz` and
   removes the uncompressed `.sql`;
4. removes dump artifacts older than `RETENTION_HOURS` (default `48`) from the
   staging directory.

Failure semantics: a failed dump, gzip test or schema/footer check logs an
`ERROR:` line (visible in `journalctl -u backup-databases.service` and as a
failed unit in `systemctl --failed`; if a local MTA is installed, an alert is
mailed to `root`), exits non-zero and leaves no unverified or partial
`.sql.gz` behind. Watchtower is deliberately not modified: the previous
verified dump remains the newest and the failure stays visible.

Installation (adjust `ExecStart` to your repository checkout path first):

```bash
sudo cp backup/backup-databases.service backup/backup-databases.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now backup-databases.timer
```

Verification and manual run:

```bash
systemctl list-timers backup-databases.timer
sudo systemctl start backup-databases.service   # run immediately
journalctl -u backup-databases.service -n 50
ls -l "${BACKUP_DIR:-./db_backup}"
./backup/backup-databases.sh                    # manual run from the checkout
```

## Recovery path per stack

Verify a staged dump before relying on it (`gzip -t <file>.sql.gz`; the
decompressed last line must be `-- Dump completed on ...`). To use the
documented restore blocks, decompress it to a mode-600 `.sql` file next to the
`.sql.gz` (`gzip -dc <file>.sql.gz > <file>.sql`) and remove that `.sql`
afterwards.

- **Nextcloud**: if an update failed, pin the previous versions in
  `nextcloud/.env` **before** starting containers:
  `NEXTCLOUD_VERSION=<previous major>` (Nextcloud cannot skip or downgrade
  majors) and/or `MARIADB_VERSION=<previous series>` (for example `11.4`).
  MariaDB has no supported in-place downgrade: start the pinned previous
  series against an empty/previous data directory and import the dump with
  the restore block in *Nextcloud Setup -> Maintenance* (it handles
  maintenance mode and the protected credentials file).
- **WordPress**: pin the previous image/MariaDB series in `wordpress/.env`
  (`WORDPRESS_VERSION`, `MARIADB_VERSION` = `13.1`) before recreating the
  stack, then import the decompressed dump with the restore block in
  *WordPress Setup -> Maintenance*.

After changing a stack's `MARIADB_VERSION` major series, run `mariadb-upgrade`
once while the bumped series is up (see *Update Runbook -> After a MariaDB
major-series change*). Without it the `mysql` system tables keep the previous
series' schema, `mariadb-dump` aborts on `SHOW PACKAGE STATUS` and the hourly
backup of that stack fails while the other stack keeps producing verified
dumps.

The one-time restore rehearsal (import a dump into a throwaway database/clean
environment and record the result, #27/#54) is an explicit rollout step for
the server owner.

# Jumphost Setup

A jumphost provides secure access to devices that are not directly reachable from the internet.

## Features
- Secure SSH tunneling
- Key-based authentication only

## Prerequisites
- Docker and Docker Compose
- Public domain name
- SSH key pair

## Setup

1. Configure environment:
```bash
cp jumphost/env.example jumphost/.env
# Edit .env with your settings
```

2. Create directories and config:
```bash
mkdir -p ${CONFIG_DIR}/sshd ${CONFIG_DIR}/.ssh
chmod 700 ${CONFIG_DIR}/.ssh
```

3. Create `${CONFIG_DIR}/sshd/sshd_config`:
```ini
GatewayPorts yes
PermitRootLogin no
PasswordAuthentication no
ChallengeResponseAuthentication no
UsePAM no
AllowTcpForwarding yes
PermitTunnel yes
PermitTTY no
ForceCommand echo 'This account is restricted to SSH forwarding only.'
```

4. Add your public key:
```bash
# Add your key to ${CONFIG_DIR}/.ssh/authorized_keys
chmod 600 ${CONFIG_DIR}/.ssh/authorized_keys
```

5. Start jumphost:
```bash
./scripts/compose.sh jumphost up -d
```

## Client Setup

The tunnel client runs on the backup server (behind NAT) and dials out to the
jumphost. Two options are essential:

- **`-o ExitOnForwardFailure=yes`** — without it ssh stays connected when the
  remote port forward cannot be bound (e.g. `Warning: remote port forwarding
  failed for listen port ...`), leaving the tunnel up but non-functional until
  someone notices. With it the bind failure exits ssh non-zero and systemd
  reconnects cleanly.
- **No ssh-agent** — use a passphrase-less key dedicated to the tunnel (or
  `-i /path/to/key`); there is no need to wrap ssh in an agent.

Recommended client command:

```bash
ssh -N -R <JUMP_PORT>:localhost:22 jumphost@<ssh.example.com> -p 2222 -o ExitOnForwardFailure=yes -o ServerAliveInterval=60 -o ServerAliveCountMax=3
```

1. Create the systemd service `/etc/systemd/system/ssh-tunnel.service` on the
   backup server (replace `<tunnel-user>`, `<JUMP_PORT>` and the key path as
   needed; do not launch it through an ssh-agent):

```ini
[Unit]
Description=Reverse SSH Tunnel to Jumphost
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=<tunnel-user>
ExecStart=/usr/bin/ssh -N -R <JUMP_PORT>:localhost:22 jumphost@<ssh.example.com> -p 2222 -o ExitOnForwardFailure=yes -o ServerAliveInterval=60 -o ServerAliveCountMax=3
# Forwarding failures (ExitOnForwardFailure) and network failures exit ssh;
# Restart=on-failure converts them into a clean reconnect.
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

2. Enable and start the service:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now ssh-tunnel
```

3. Verify the tunnel from the jumphost side:
```bash
ssh -o BatchMode=yes -p 2222 jumphost@'<ssh.example.com>' true
nc -zv '<ssh.example.com>' '<JUMP_PORT>'          # listener must exist
```

### Tunnel Liveness

`systemd` only restarts the client when ssh exits; a tunnel can also be
*up but unreachable* (e.g. a stale listener or a down port forward). A refused
connection on `<JUMP_PORT>` is indistinguishable from a down backup host
without an explicit check, so monitor liveness instead of discovering it during
a restore:

- **Port probe** from the jumphost side / monitoring host: `nc -zv -w 5
  <ssh.example.com> <JUMP_PORT>` (or an ssh login probe to the backup server's
  `ssh-hook` account on that port). `<JUMP_PORT>` is open exactly while the
  remote forward is bound.
- **Dead-man's-switch** from the backup server: a periodic outbound report
  (e.g. via the monitoring stack, see #35) that alerts when expected reports
  stop arriving — analogous to a pull-backup "last successful sync" check.
- Locally on the backup server: `systemctl is-active ssh-tunnel` and
  `journalctl -u ssh-tunnel -g 'remote port forwarding failed'` should show
  recent reconnects instead of an indefinite silent failure.

Applying this hardened unit to the live tunnel host (backup server) is the
owner rollout step.

## Usage

Access the backup server through the jumphost's published tunnel port (the
`ssh-hook` account lives on the backup server, not on the jumphost):
```bash
ssh -p '<JUMP_PORT>' ssh-hook@'<ssh.example.com>'
```


# Monitoring

1. Check container health:
```bash
./scripts/compose.sh jumphost ps
```

2. View logs:
```bash
./scripts/compose.sh jumphost logs
```

## Troubleshooting

1. Common issues:
   - If tunnel fails, check SSH service on remote device
   - If connection drops, verify ServerAlive settings
   - If access denied, check authorized_keys permissions
   - If port conflicts, verify port availability

2. Connection testing:
```bash
# Test SSH connection to the jumphost
ssh -p 2222 jumphost@'<ssh.example.com>'

# Test tunnel port (only open while the backup-server tunnel is connected)
nc -zv '<ssh.example.com>' '<JUMP_PORT>'
```

## Monitoring

Stack components:
- Loki: Log aggregation and storage (30 day retention)
- Prometheus: Metrics collection and storage
- Grafana: Visualization, dashboards and provisioned alert rules
- Promtail: Legacy host log shipper (out of scope here, see issue #34)
- fail2ban: Security monitoring

### Setup

The monitoring stack must be started **before** installing the Loki Docker
plugin and recreating the other stacks (see *Required Docker Plugins*), so
that Loki is listening on `127.0.0.1:3100`.

1. Create directories:
```bash
mkdir -p ${MONITORING_DATA_DIR}/{prometheus/{config,data},grafana/provisioning/{datasources,alerting},grafana_logs,loki/{data,config,compactor},promtail/config,fail2ban/{jail.d,filter.d,action.d,db}}
chmod -R 755 ${MONITORING_DATA_DIR}
chown -R 65534:65534 ${MONITORING_DATA_DIR}/prometheus/data
chown -R 10001:10001 ${MONITORING_DATA_DIR}/loki
chown -R 1000:1000 ${MONITORING_DATA_DIR}/grafana ${MONITORING_DATA_DIR}/grafana_logs
```

2. Copy configs (from the `monitoring` directory):
```bash
cp prometheus.yml ${MONITORING_DATA_DIR}/prometheus/config/
cp loki-config.yml ${MONITORING_DATA_DIR}/loki/config/
cp promtail-config.yml ${MONITORING_DATA_DIR}/promtail/config/
cp -r grafana/provisioning/* ${MONITORING_DATA_DIR}/grafana/provisioning/
cp grafana-jail.conf ${MONITORING_DATA_DIR}/fail2ban/jail.d/
# fail2ban resolves filters by file name: the jail references `filter = grafana`,
# so the copy MUST end up as filter.d/grafana.conf (rename on copy).
cp grafana-filter.conf ${MONITORING_DATA_DIR}/fail2ban/filter.d/grafana.conf
cp iptables-multiport-docker.conf ${MONITORING_DATA_DIR}/fail2ban/action.d/
```

3. Configure alert e-mail delivery in `monitoring/.env` (never commit real
   credentials). The template contains safe placeholders:
   ```bash
   GF_SMTP_ENABLED=true
   GF_SMTP_HOST=smtp.example.com:587
   GF_SMTP_USER=alerts@example.com
   GF_SMTP_PASSWORD="<smtp-password>"
   GF_SMTP_FROM_ADDRESS=alerts@example.com
   GF_SMTP_FROM_NAME=Infrastructure Alerts
   GF_SERVER_ROOT_URL=https://grafana.example.com
   ALERT_EMAIL_TO="<recipient@example.com>"
   ```
   `GF_SMTP_*` configures Grafana's SMTP transport; `ALERT_EMAIL_TO` is the
   recipient of the provisioned e-mail contact point (`email-alerts`).
   `GF_SERVER_ROOT_URL` is the public URL used for links inside alert
   notifications ("View alert"); point it at the reverse-proxy vhost (see
   `proxy/grafana.conf`) once that is activated.

4. Verify the `loki` plugin is installed and enabled (`docker plugin ls`),
   then start the stack:
```bash
./scripts/compose.sh monitoring up -d
```

### Centralized container logging (Loki)

All stacks (jitsi, nextcloud, wordpress, proxy, jumphost, watchtower, boinc
and monitoring) ship an **active** `logging:` block using the `loki` Docker
logging driver. Every container log therefore lands in Loki with these labels:

- `container_name` = Docker container name (`{{.Name}}`)
- `service` = stack name (jitsi, nextcloud, wordpress, proxy, jumphost,
  watchtower, boinc, monitoring) and matching `loki-tenant-id`
- Loki tenant `loki-tenant-id` = stack name (one log stream partition per stack)

Loki and Promtail themselves keep rotated `json-file` logs (`max-size`/
`max-file`) on purpose: shipping Loki's own logs back into Loki would create
a self-feeding log loop. Promtail's host-side config is left untouched
(follow-up migration to Grafana Alloy is issue #34).

Loki publishes `127.0.0.1:3100` only (loopback, declared in
`docs/port-matrix.yml`, no UFW/DOCKER-USER rule). The driver runs on the host,
so every compose file uses `http://localhost:3100/loki/api/v1/push`, never a
container DNS name.

Retention: `monitoring/loki-config.yml` enables the compactor
(`retention_enabled: true`) with `limits_config.retention_period: 720h`
(**30 days**) and a persistent compactor working directory
(`${MONITORING_DATA_DIR}/loki/compactor` mounted at `/loki/compactor`).

**No healthchecks on loki/promtail (by design):** the official images ship
neither a shell nor an HTTP client (removed with Loki 3.6.0,
grafana/loki#20149), so any in-container Docker healthcheck fails
structurally — both services showed as permanently `unhealthy` while
actually working. `docker ps` therefore shows a plain `Up` for both.
Actual health monitoring lives in the alerting pipeline instead: queries
against a dead Loki trip the `execErrState: Error` (DatasourceError)
handler of every provisioned rule, and the *log ingestion stalled* rule
fires when no container log lines arrive within 5 minutes. Note that
after a restart Loki answers `503 Ingester not ready: waiting for 15s
after being ready` on `/ready` for ~40 seconds (longer on non-empty
volumes) — that startup window is normal, not a defect; poll instead of
assuming a fixed delay.

Verify after rollout:
```bash
curl -fsS http://127.0.0.1:3100/ready
docker plugin ls
# In Grafana Explore -> Loki: logs appear per stack,
# e.g. {service="proxy"} or {service="nextcloud"}
```

### Detection and alerting

Grafana provisioning lives in the repo under
`monitoring/grafana/provisioning/` (copied to
`${MONITORING_DATA_DIR}/grafana/provisioning/`, bind-mounted read-only at
`/etc/grafana/provisioning`):

- `datasources/datasources.yml`: Prometheus (`http://prometheus:9090`) and
  Loki (`http://loki:3100`) datasources.
- `alerting/rules.yml`, `contact-points.yml`, `notification-policies.yml`:
  unified alerting rules delivered via the `email-alerts` contact point.

Provisioned rules:
1. **fail2ban ban spike** (Loki): more than 5 fail2ban `Ban` log lines in one
   hour across the monitoring/nextcloud stacks
   (`{service=~"monitoring|nextcloud"} |= " Ban "`).
2. **Container restart or disappearance outside the Watchtower window**
   (Prometheus/cAdvisor): fires when a container started recently
   (`container_start_time_seconds`) or has not been seen for more than 2
   minutes (`container_last_seen`) outside the hourly Watchtower window
   (HH:13:10). The guard suppresses minute-of-hour :13-:18 (the update
   minute plus the 300s post-recreate window), so it is timezone- and
   DST-independent; widen the upper bound if sessions drift later than :18.
3. **Log ingestion stalled** (Loki): fewer than 100 container log lines —
   or no data at all — from the loki Docker driver across all stacks
   within 5 minutes (`sum(count_over_time({service=~".+"}[5m]))`,
   `noDataState: Alerting`, the one rule where NoData firing is the point).
   This rule is the replacement safety net for the deliberately omitted
   compose healthchecks on loki/promtail (see *Centralized container
   logging*). Known gap: it watches the Docker driver pipeline only —
   promtail's host-log shipping is not covered until the Alloy
   migration (issue #34).

Live verification / test notification:
1. In Grafana go to *Alerting -> Contact points -> `email-alerts` -> Test*
   and send a test notification (requires `GF_SMTP_ENABLED=true` and valid
   SMTP credentials in `monitoring/.env`).
2. Trigger each rule once in a safe way, e.g. restart a non-critical
   container outside the Watchtower window (`docker restart boinc`) or test
   fail2ban with a documentation IP; confirm the e-mail arrives and resolve
   the alert.

Follow-ups deliberately **not** hacked into containers (they need host
journald, which the monitoring stack cannot read): jumphost/host sshd
authentication failures and successes from untrusted IPs, and systemd units
in failed state. Those are tracked as a journald-based detection follow-up.

### Usage

1. Access Grafana through the reverse proxy (`grafana.<your-domain>`) or
   locally on `http://127.0.0.1:3000`
   - Default login: admin/password from the env file
   - Datasources are provisioned automatically (Prometheus `http://prometheus:9090`,
     Loki `http://loki:3100`)

3. Security monitoring:
```bash
# Check fail2ban status (monitoring stack fail2ban container)
docker exec ${FAIL2BAN_CONTAINER_NAME:-monitoring_fail2ban} fail2ban-client status grafana

# View banned IPs
docker exec ${FAIL2BAN_CONTAINER_NAME:-monitoring_fail2ban} fail2ban-client status
```

### Agent read-only log access (Loki)

Sandboxed agents (Hermes, OpenCode — no shell on the server) can query
Loki read-only through the Grafana vhost:
`https://grafana.<your-domain>/loki-readonly/…` (issue #93).

The proxy enforces read-only: nginx whitelists exactly the read endpoints
(`query`, `query_range`, `labels`, `label/<name>/values`, `series`,
`index/stats`, `format_query`) and answers `403` for everything else under
the prefix — `/loki/api/v1/push`, the delete API and admin endpoints never
reach Loki, even with valid credentials. Loki has no native auth, so the
proxy adds basic auth; the `loki` service is attached to `proxy_network`
(`docker-compose.monitoring.yml`) so nginx can resolve it via Docker DNS.

Setup (on the server):

1. Create the htpasswd entry **before** activating the 443 block of
   `proxy/grafana.conf`. `nginx -t` does *not* validate
   `auth_basic_user_file`: the nginx *worker* opens the file at request
   time — a missing file answers 403 on auth requests, an unreadable
   file 500, while the proxy keeps starting cleanly. The worker runs as
   UID 101 (`user nginx;` in the official image), so the file must be
   owned by that UID — `chmod 600` alone would 500 every authenticated
   request:
```bash
PW="$(openssl rand -base64 24)"
printf 'agent-ro:%s\n' "$(openssl passwd -apr1 "$PW")" \
  > ${NGINX_DATA_DIR}/config/services-config/loki-readonly.htpasswd
sudo chown 101:101 ${NGINX_DATA_DIR}/config/services-config/loki-readonly.htpasswd
sudo chmod 600 ${NGINX_DATA_DIR}/config/services-config/loki-readonly.htpasswd
# Store $PW in your password manager now; the plaintext is shown only here.
```

2. Activate the Grafana 443 server block (including the `loki-readonly`
   locations, see *SSL Configuration*), then test and reload (reload, not
   restart — no dropped requests, same pattern as the certbot renewal):
```bash
docker exec nginx_reverse_proxy nginx -t && \
  docker exec nginx_reverse_proxy nginx -s reload
```

3. Verify the security matrix:
```bash
# Unauthenticated -> 401
curl -s -o /dev/null -w '%{http_code}\n' \
  https://grafana.<your-domain>/loki-readonly/api/v1/labels
# Authenticated read -> 200
curl -su "agent-ro:$PW" -o /dev/null -w '%{http_code}\n' \
  https://grafana.<your-domain>/loki-readonly/api/v1/labels
# Write endpoint -> 403 (blocked at the proxy, never reaches Loki)
curl -su "agent-ro:$PW" -o /dev/null -w '%{http_code}\n' -X POST \
  https://grafana.<your-domain>/loki-readonly/api/v1/push
```

Agent-side query example (LogQL over the plain HTTP API):
```bash
curl -su "agent-ro:$PW" -G \
  https://grafana.<your-domain>/loki-readonly/api/v1/query_range \
  --data-urlencode 'query={service="nextcloud"} |= "ERROR"' \
  --data-urlencode 'limit=50'
```

Credential discipline: the password never goes into the repo, chat or
container logs — only into the htpasswd file on the server and the agents'
secret store.

# BOINC Setup

Optional stack for contributing idle CPU time to BOINC projects with the
official `boinc/client` image. Not part of the core reference deployment.

## Prerequisites

- Docker and Docker Compose installed
- A host directory for BOINC's data (`BOINC_DATA_DIR`, default `/opt/appdata/boinc`)

## Configuration

```bash
cd boinc
cp env.example .env
# Edit .env: set BOINC_GUI_RPC_PASSWORD (protects the client's remote
# control port - keep it set even for a purely local setup) and your
# project/account data (BOINC_PROJECTS, BOINC_USERNAME, BOINC_EMAIL,
# BOINC_PROJECT_KEYS)
```

Resource limits (`BOINC_MEM_LIM`/`BOINC_CPU_LIM` plus reservations) and the
image series (`BOINC_VERSION`) are documented in `boinc/env.example`.

## Deployment

```bash
docker compose -f docker-compose.boinc.yml up -d
```

No reverse proxy integration: the client has no web UI, it attaches to the
configured projects on its own and is managed through the container's
`boinccmd` or a BOINC Account Manager.

