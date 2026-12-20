#!/bin/sh
# Guarded Docker Compose invocation for this repository (#68).
#
# Usage: scripts/compose.sh <stack> [docker-compose-args...]
#
# The wrapper owns the -f file set per stack so an invocation cannot silently
# drop a required local overlay:
#   * nextcloud: nextcloud/docker-compose.nextcloud.yml
#                + nextcloud/docker-compose.nextcloud.local.yml (REQUIRED)
#   * all other stacks: their single */docker-compose.<stack>.yml
#
# Fails safe: if the Nextcloud overlay file is missing, it aborts before
# calling Docker instead of recreating the stack without its overlay volumes.
set -eu

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
REPO_ROOT=$(CDPATH='' cd -- "$SCRIPT_DIR/.." && pwd)

usage() {
    cat >&2 <<'EOF'
Usage: scripts/compose.sh <stack> [docker-compose-args...]

Stacks: boinc jitsi jumphost monitoring nextcloud proxy watchtower wordpress

Examples:
  ./scripts/compose.sh nextcloud up -d
  ./scripts/compose.sh proxy --profile certbot run --rm certbot certonly ...

The wrapper selects the correct -f set itself (nextcloud always includes its
local overlay and refuses to run if that file is missing). Do not pass -f,
--file, -p, --project-name or --project-directory yourself.
EOF
}

if [ "$#" -lt 1 ]; then
    usage
    exit 2
fi
stack="$1"
shift
case "$stack" in
    -h|--help)
        usage
        exit 0
        ;;
    nextcloud)
        base="$REPO_ROOT/nextcloud/docker-compose.nextcloud.yml"
        overlay="$REPO_ROOT/nextcloud/docker-compose.nextcloud.local.yml"
        ;;
    boinc) base="$REPO_ROOT/boinc/docker-compose.boinc.yml" ;;
    jitsi) base="$REPO_ROOT/jitsi/docker-compose.jitsi.yml" ;;
    jumphost) base="$REPO_ROOT/jumphost/docker-compose.jumphost.yml" ;;
    monitoring) base="$REPO_ROOT/monitoring/docker-compose.monitoring.yml" ;;
    proxy) base="$REPO_ROOT/proxy/docker-compose.proxy.yml" ;;
    watchtower) base="$REPO_ROOT/watchtower/docker-compose.watchtower.yml" ;;
    wordpress) base="$REPO_ROOT/wordpress/docker-compose.wordpress.yml" ;;
    *)
        echo "ERROR: unknown stack '$stack'" >&2
        usage
        exit 2
        ;;
esac

# Refuse caller-supplied compose-file/project options before the subcommand;
# after the subcommand, -f can legitimately be a command flag (e.g. logs -f).
seen_command=0
for arg in "$@"; do
    case "$arg" in
        -*)
            if [ "$seen_command" -eq 0 ]; then
                case "$arg" in
                    -f|-f=*|--file|--file=*|-p|-p=*|--project-name|--project-name=*|--project-directory|--project-directory=*)
                        echo "ERROR: '$arg' is not allowed - the wrapper owns the compose file set" >&2
                        exit 2
                        ;;
                esac
            fi
            ;;
        *)
            seen_command=1
            ;;
    esac
done

if [ ! -f "$base" ]; then
    echo "ERROR: compose file not found: $base" >&2
    exit 1
fi

if [ "$stack" = "nextcloud" ]; then
    if [ ! -f "$overlay" ]; then
        echo "ERROR: Nextcloud requires the local overlay but $overlay is missing." >&2
        echo "Refusing to run without it (would silently drop overlay volumes)." >&2
        echo "Create it (minimal 'services: {}' or the local volume overrides) and retry." >&2
        exit 1
    fi
fi

if ! command -v docker >/dev/null 2>&1; then
    echo "ERROR: docker CLI not found in PATH" >&2
    exit 127
fi

# A caller's COMPOSE_FILE must not smuggle in extra/partial file sets.
unset COMPOSE_FILE

if [ "$stack" = "nextcloud" ]; then
    exec docker compose -f "$base" -f "$overlay" "$@"
fi
exec docker compose -f "$base" "$@"
