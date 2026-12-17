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
#   no session writes to the database while it is dumped. An EXIT trap
#   switches maintenance mode off again on success, on errors and on
#   interruption (Ctrl-C / SIGTERM). If maintenance mode was already enabled
#   before the script ran, it is left untouched.
#   Only SIGKILL cannot be trapped; if the script was killed that way, run
#   `docker exec -u www-data nextcloud_app php occ maintenance:mode --off`.
# - Credentials never appear in shell history or the host process list:
#   docker exec inherits the container environment, so the root password is
#   read from the container's own MYSQL_ROOT_PASSWORD variable (ROOT_PASSWORD
#   from nextcloud/.env) into a protected defaults file (umask 077) inside the
#   DB container and passed to mariadb-dump via --defaults-extra-file. The
#   file is removed again when the script exits.
# - mariadb-dump runs with --single-transaction (consistent InnoDB snapshot
#   without table locks), --quick (rows are streamed instead of buffered) and
#   --routines --triggers --events (everything the application owns).
# - The backup is only kept if mariadb-dump succeeded AND the dump carries
#   mariadb-dump's end marker ("Dump completed"). Incomplete artifacts are
#   deleted and the script exits non-zero, so a failed dump can never be
#   mistaken for a valid backup.
#
# Restore procedure: see README.md ("Nextcloud Setup" -> Maintenance).

set -eu

DB_CONTAINER="${NEXTCLOUD_DB_CONTAINER_NAME:-nextcloud_db}"
APP_CONTAINER="${NEXTCLOUD_APP_CONTAINER_NAME:-nextcloud_app}"
BACKUP_DIR="${BACKUP_DIR:-.}"
CRED_FILE="/var/tmp/mariadb-backup.cnf"

die() {
    echo "ERROR: $*" >&2
    exit 1
}

occ() {
    docker exec -u www-data "$APP_CONTAINER" php occ "$@"
}

we_enabled_maintenance=0

cleanup() {
    # Never leave Nextcloud locked in maintenance mode because the backup
    # failed or was interrupted.
    if [ "$we_enabled_maintenance" = 1 ]; then
        occ maintenance:mode --off >/dev/null 2>&1 || true
    fi
    docker exec "$DB_CONTAINER" rm -f "$CRED_FILE" 2>/dev/null || true
}
trap cleanup EXIT

command -v docker >/dev/null 2>&1 || die "docker is not installed"

mkdir -p "$BACKUP_DIR"
backup_file="$BACKUP_DIR/nextcloud_db_backup_$(date +%Y-%m-%d_%H%M%S).sql"
umask 077

# Build the credentials file inside the container from the container's own
# environment. ROOT_PASSWORD must not contain a double quote or backslash,
# because option files cannot represent them safely in a quoted value.
if ! docker exec "$DB_CONTAINER" sh -c '
    umask 077 &&
    case "$MYSQL_ROOT_PASSWORD" in *\"*|*\\*)
        echo "ERROR: ROOT_PASSWORD must not contain a double quote or backslash" >&2
        exit 78
    esac &&
    printf "[client]\nuser=root\npassword=\"%s\"\n" "$MYSQL_ROOT_PASSWORD" > /var/tmp/mariadb-backup.cnf
'; then
    die "could not prepare credentials in container $DB_CONTAINER (is it running?)"
fi

# Block logins and writes for the duration of the dump.
if occ maintenance:mode | grep -q "enabled"; then
    echo "Nextcloud maintenance mode is already enabled - leaving it enabled after the backup."
else
    occ maintenance:mode --on >/dev/null || die "could not enable Nextcloud maintenance mode"
    we_enabled_maintenance=1
fi

if ! docker exec "$DB_CONTAINER" sh -c '
    exec mariadb-dump --defaults-extra-file=/var/tmp/mariadb-backup.cnf \
        --single-transaction --quick --routines --triggers --events \
        "$MYSQL_DATABASE"
' > "$backup_file"; then
    rm -f "$backup_file"
    die "mariadb-dump failed - no backup was created"
fi

# A complete dump always ends with "-- Dump completed on ...". Without that
# footer the dump was interrupted (e.g. full disk) and is not usable.
if ! grep -q "Dump completed on" "$backup_file"; then
    rm -f "$backup_file"
    die "dump is incomplete (end marker missing) - no backup was created"
fi

echo "Backup OK: $backup_file ($(wc -c < "$backup_file") bytes)"
