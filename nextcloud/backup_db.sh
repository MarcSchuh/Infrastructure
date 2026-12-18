#!/bin/sh
# Create a verified logical backup of the Nextcloud MariaDB database.
#
# Usage: [BACKUP_DIR=/path/to/backups] ./backup_db.sh
#
# The dump is written to $BACKUP_DIR (default: current directory) as
# nextcloud_db_backup_<timestamp>.sql with mode 600.
#
# How the backup stays safe:
# - Nextcloud is put into maintenance mode for the duration of the dump so
#   no session writes to the database while it is dumped. The bookkeeping
#   flag is set BEFORE the mode is switched on and an EXIT trap - also
#   triggered explicitly on Ctrl-C (SIGINT) and SIGTERM - switches
#   maintenance mode off again on success, on errors and on interruption.
#   If the switch-on itself fails or is interrupted, the trap still disables
#   the mode (occ maintenance:mode --off is safe to re-run). If maintenance
#   mode was already enabled before the script ran, it is left untouched.
#   A failure to disable maintenance mode is surfaced: the script exits
#   non-zero and prints the manual recovery command.
#   Only SIGKILL cannot be trapped; if the script was killed that way, run
#   `docker exec -u www-data nextcloud_app php occ maintenance:mode --off`.
# - Credentials never appear in shell history or the host process list:
#   docker exec inherits the container environment, so the root password is
#   read from the container's own MYSQL_ROOT_PASSWORD variable (ROOT_PASSWORD
#   from nextcloud/.env) into a protected defaults file (umask 077) inside the
#   DB container and passed to mariadb-dump via --defaults-extra-file. The
#   file is removed again when the script exits - also on failure or
#   interruption (Ctrl-C / SIGTERM); its removal failure is fatal.
# - mariadb-dump runs with --single-transaction (consistent InnoDB snapshot
#   without table locks), --quick (rows are streamed instead of buffered) and
#   --routines --triggers --events (everything the application owns).
# - The dump is staged in a unique temporary file on the same filesystem as
#   the final backup and only renamed (published) after mariadb-dump
#   succeeded AND the dump ends with mariadb-dump's end marker ("Dump
#   completed on ..."). An interrupted or truncated dump therefore can never
#   be mistaken for a valid backup: no artifact is left behind and the script
#   exits non-zero.
#
# Restore procedure: see README.md ("Nextcloud Setup" -> Maintenance).

set -eu

DB_CONTAINER="${NEXTCLOUD_DB_CONTAINER_NAME:-nextcloud_db}"
APP_CONTAINER="${NEXTCLOUD_APP_CONTAINER_NAME:-nextcloud_app}"
BACKUP_DIR="${BACKUP_DIR:-.}"
CRED_FILE="/var/tmp/mariadb-backup.$$.cnf"

die() {
    echo "ERROR: $*" >&2
    exit 1
}

occ() {
    docker exec -u www-data "$APP_CONTAINER" php occ "$@"
}

backup_file=""
stage_file=""
cred_prepared=0
we_enabled_maintenance=0

cleanup() {
    status=$?
    trap - EXIT INT TERM
    # Remove the credentials file first (security), then restore the service,
    # then drop the staging file. Each step is guarded: a failure in one must
    # not abort the remaining cleanup under `set -e`.
    if [ "$cred_prepared" = 1 ]; then
        if ! docker exec "$DB_CONTAINER" rm -f "$CRED_FILE" 2>/dev/null; then
            echo "ERROR: could not remove $CRED_FILE from $DB_CONTAINER - remove it manually" >&2
            [ "$status" -eq 0 ] && status=1
        fi
    fi
    if [ "$we_enabled_maintenance" = 1 ]; then
        if ! occ maintenance:mode --off >/dev/null 2>&1; then
            echo "ERROR: could not disable Nextcloud maintenance mode - do it manually:" >&2
            echo "  docker exec -u www-data $APP_CONTAINER php occ maintenance:mode --off" >&2
            [ "$status" -eq 0 ] && status=1
        fi
    fi
    if [ -n "$stage_file" ]; then
        if ! rm -f "$stage_file" 2>/dev/null; then
            echo "ERROR: could not remove staging file $stage_file" >&2
            [ "$status" -eq 0 ] && status=1
        fi
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

command -v docker >/dev/null 2>&1 || die "docker is not installed"

mkdir -p "$BACKUP_DIR"
timestamp="$(date +%Y-%m-%d_%H%M%S)"
backup_file="$BACKUP_DIR/nextcloud_db_backup_$timestamp.sql"
# Fail fast if this backup name is already taken (two runs in the same
# second); the publish step below re-checks to close the TOCTOU window.
if [ -e "$backup_file" ]; then
    die "a backup for this timestamp already exists: $backup_file"
fi
# Unique staging file next to the final backup (same filesystem, so the
# publish step below is an atomic rename).
stage_file="$BACKUP_DIR/.nextcloud_db_backup_$timestamp.$$.part"
umask 077
# noclobber: an unexpected pre-existing staging file aborts the run instead
# of being followed or overwritten.
set -C

# Build the credentials file inside the container from the container's own
# environment. `set -C` (noclobber) creates it exclusively: a pre-existing
# file or symlink (planted e.g. via an in-container write primitive in the
# world-writable /var/tmp) makes the run fail instead of writing the root
# password into attacker-controlled storage. ROOT_PASSWORD must not contain a double quote or backslash,
# because option files cannot represent them safely in a quoted value.
if ! docker exec "$DB_CONTAINER" sh -c '
    set -C &&
    umask 077 &&
    case "$MYSQL_ROOT_PASSWORD" in *\"*|*\\*)
        echo "ERROR: ROOT_PASSWORD must not contain a double quote or backslash" >&2
        exit 78
    esac &&
    printf "[client]\nuser=root\npassword=\"%s\"\n" "$MYSQL_ROOT_PASSWORD" > "$1"
' sh "$CRED_FILE"; then
    die "could not prepare credentials in container $DB_CONTAINER (is it running?)"
fi
cred_prepared=1

# Block logins and writes for the duration of the dump. The flag is set
# BEFORE the mode is switched on: if the script dies at any point after that
# - including while the switch-on is still running - the EXIT trap knows
# that it must switch the mode off again.
mode="$(occ maintenance:mode)" || die "could not query Nextcloud maintenance mode (is $APP_CONTAINER running?)"
if printf '%s' "$mode" | grep -q "enabled"; then
    echo "Nextcloud maintenance mode is already enabled - leaving it enabled after the backup."
else
    we_enabled_maintenance=1
    occ maintenance:mode --on >/dev/null || die "could not enable Nextcloud maintenance mode"
fi

if ! docker exec "$DB_CONTAINER" sh -c '
    exec mariadb-dump --defaults-extra-file="$1" \
        --single-transaction --quick --routines --triggers --events \
        "$MYSQL_DATABASE"
' sh "$CRED_FILE" > "$stage_file"; then
    die "mariadb-dump failed - no backup was created"
fi

# A complete dump always ends with the "-- Dump completed on ..." marker as
# its last line. Anything else means the dump was interrupted (e.g. full
# disk) and is not usable.
if ! tail -n 1 "$stage_file" | grep -q "^-- Dump completed on"; then
    die "dump is incomplete (end marker missing) - no backup was created"
fi

# Publish atomically: the backup only appears under its final name once it
# is complete and validated (re-checking the existing backup closes the
# TOCTOU window of the fail-fast check above).
if [ -e "$backup_file" ]; then
    die "a backup for this timestamp already exists: $backup_file"
fi
if ! mv -f "$stage_file" "$backup_file"; then
    die "could not publish the backup as $backup_file"
fi
stage_file=""

echo "Backup OK: $backup_file ($(wc -c < "$backup_file") bytes)"
