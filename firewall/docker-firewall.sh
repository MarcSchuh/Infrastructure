#!/bin/sh
# Restrict externally reachable Docker-published ports (IPv4 and IPv6).
#
# Docker publishes ports below the host INPUT chain (UFW), so IPv4
# publications bypass UFW; all forwarded traffic traverses the Docker-managed
# DOCKER-USER chain, where this policy is applied (iptables and ip6tables).
# Rules are scoped to -i $WAN_INTERFACE so inter-container bridge traffic
# (br-*/docker0, e.g. nginx -> nextcloud/jitsi) is untouched, and match the
# ORIGINAL destination port (--ctorigdstport = external host port before DNAT,
# correct even for non-1:1 publications like a planned 2200:22). IPv6 note:
# with userland-proxy=true on IPv4-only bridges IPv6 published traffic goes
# through host docker-proxy -> INPUT (UFW); the ip6tables rules take over once
# the networks are IPv6-enabled (docs/port-matrix.yml, IPv6 decision).
#
# Idempotent: flushes DOCKER-USER and rebuilds it; run via
# firewall/docker-firewall.service (After=docker.service) at every boot.
#
# Fail-closed ordering: right after the flush, the scoped DROP rule is
# appended first and the allow rules are inserted above it. A failure or
# interruption mid-apply therefore leaves at worst an over-blocking chain
# (missing allows), never an open one, and the unfiltered window between
# flush and policy shrinks to a single iptables call.
set -eu

ALLOWED_TCP_PORTS="80 443 2222 2223"
ALLOWED_UDP_PORTS="10000"

WAN_INTERFACE="${WAN_INTERFACE:-}"
if [ -z "$WAN_INTERFACE" ]; then
    echo "ERROR: WAN_INTERFACE is not set - copy firewall/env.example to /etc/default/docker-firewall and set the external interface (e.g. eth0)" >&2
    exit 1
fi
case "$WAN_INTERFACE" in
    *[!A-Za-z0-9_.-]*)
        echo "ERROR: WAN_INTERFACE contains invalid characters: '$WAN_INTERFACE'" >&2
        exit 1
        ;;
esac
if ! ip link show dev "$WAN_INTERFACE" >/dev/null 2>&1; then
    echo "ERROR: WAN_INTERFACE '$WAN_INTERFACE' does not exist on this host (see firewall/env.example)" >&2
    exit 1
fi

check_family() {
    cmd="$1"
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "ERROR: $cmd is not installed - IPv4 and IPv6 filtering require both iptables and ip6tables" >&2
        return 1
    fi
    if ! "$cmd" -S DOCKER-USER >/dev/null 2>&1; then
        echo "ERROR: $cmd has no DOCKER-USER chain - is Docker running with $cmd support? IPv4 and IPv6 filtering require a running Docker daemon." >&2
        return 1
    fi
}

apply_family() {
    cmd="$1"
    "$cmd" -F DOCKER-USER
    # Drop first (fail-closed), then insert the allow rules above it.
    "$cmd" -A DOCKER-USER -i "$WAN_INTERFACE" -j DROP
    for port in $ALLOWED_TCP_PORTS; do
        "$cmd" -I DOCKER-USER 1 -i "$WAN_INTERFACE" -p tcp -m conntrack --ctorigdstport "$port" -j RETURN
    done
    for port in $ALLOWED_UDP_PORTS; do
        "$cmd" -I DOCKER-USER 1 -i "$WAN_INTERFACE" -p udp -m conntrack --ctorigdstport "$port" -j RETURN
    done
    # Inserted last at position 1, so established/related is evaluated first.
    "$cmd" -I DOCKER-USER 1 -i "$WAN_INTERFACE" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
}

# Preflight both families before flushing anything, so a missing binary or
# chain cannot leave IPv4 filtered and IPv6 unfiltered (or vice versa).
check_family iptables
check_family ip6tables
apply_family iptables
apply_family ip6tables
