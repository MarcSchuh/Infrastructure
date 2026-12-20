#!/bin/sh
# Hourly verified database dumps (Nextcloud + WordPress) immediately before
# the Watchtower update window (HH:13:10, six-field schedule).
#
# Run by backup/backup-databases.timer on the host (Hourly at HH:05:00):
# reuses the existing verified dump scripts (nextcloud/backup_db.sh,
# wordpress/backup_db.sh), gzips each dump, verifies the gzip stream plus
# table/schema and completion marker, publishes only the verified .sql.gz
# atomically, enforces a 48h retention window and prevents overlapping runs
# with flock. Credentials stay inside the DB containers (defaults-extra-file
# created by the backup scripts; never in argv or on the host).
#
# Failure semantics: an ERROR line is printed (journald / systemd --failed)
# and, if a local MTA is installed, mailed to root; the script exits non-zero
# and leaves no unverified/partial .sql.gz behind. Watchtower is not modified
# - a failed run simply means the previous verified dump remains the newest.
set -eu

alert() {
    echo "ERROR: $*" >&2
    if command -v sendmail >/dev/null 2>&1; then
        printf 'Subject: [backup-databases] database backup alert on %s\n\n%s\n\nHost: %s\n' \
            "$(hostname)" "$*" "$(hostname)" | sendmail root 2>/dev/null || true
    fi
}

REPO_DIR="${INFRASTRUCTURE_REPO_DIR:-$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)}"
BACKUP_DIR="${BACKUP_DIR:-$REPO_DIR/db_backup}"
RETENTION_HOURS="${RETENTION_HOURS:-48}"

case "$RETENTION_HOURS" in
    ''|*[!0-9]*)
        alert "RETENTION_HOURS must be a whole number of hours (got '$RETENTION_HOURS')"
        exit 1
        ;;
esac

for tool in flock gzip; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        alert "$tool is required but not installed"
        exit 1
    fi
done

umask 077
mkdir -p "$BACKUP_DIR"
LOCK_FILE="$BACKUP_DIR/.backup-databases.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    alert "another backup run is already active ($LOCK_FILE) - refusing to overlap"
    exit 1
fi

current_part=""
cleanup() {
    if [ -n "$current_part" ]; then
        rm -f "$current_part" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

overall=0

compress_and_verify() {
    stack="$1"
    sql="$2"
    gz="${sql}.gz"
    current_part="$BACKUP_DIR/.$(basename "$gz").$$.part"

    if [ -e "$gz" ]; then
        alert "$stack: refusing to overwrite existing $gz"
        rm -f "$sql"
        return 1
    fi
    if ! gzip -c "$sql" > "$current_part"; then
        rm -f "$current_part" "$sql"
        alert "$stack: gzip failed for $sql"
        return 1
    fi
    if ! gzip -t "$current_part"; then
        rm -f "$current_part" "$sql"
        alert "$stack: gzip integrity test failed for $sql"
        return 1
    fi
    tables="$(gzip -dc "$current_part" | grep -c '^CREATE TABLE' || true)"
    [ -n "$tables" ] || tables=0
    if [ "$tables" -lt 1 ]; then
        rm -f "$current_part" "$sql"
        alert "$stack: dump $sql contains no CREATE TABLE schema information"
        return 1
    fi
    if ! gzip -dc "$current_part" | tail -n 1 | grep -q '^-- Dump completed on'; then
        rm -f "$current_part" "$sql"
        alert "$stack: dump $sql is missing the completion marker"
        return 1
    fi
    if ! mv -f "$current_part" "$gz"; then
        rm -f "$current_part" "$sql"
        alert "$stack: could not publish $gz"
        return 1
    fi
    current_part=""
    if ! rm -f "$sql"; then
        alert "$stack: $gz is published but removing uncompressed $sql failed"
        return 1
    fi
    echo "OK: $stack verified dump $gz ($(wc -c < "$gz") bytes, $tables tables, gzip+footer verified)"
    return 0
}

run_stack() {
    stack="$1"
    script="$REPO_DIR/$stack/backup_db.sh"
    if [ ! -x "$script" ]; then
        alert "$stack: backup script missing or not executable: $script"
        overall=1
        return
    fi
    if ! output=$(BACKUP_DIR="$BACKUP_DIR" "$script" 2>&1); then
        printf '%s\n' "$output" >&2
        alert "$stack: database dump failed - no new verified dump for this run"
        overall=1
        return
    fi
    printf '%s\n' "$output"
    sql="$(printf '%s\n' "$output" | sed -n 's/^Backup OK: \(.*\) (.* bytes)$/\1/p' | tail -n 1)"
    if [ -z "$sql" ] || [ ! -f "$sql" ]; then
        alert "$stack: backup script did not report an existing dump file"
        overall=1
        return
    fi
    if ! compress_and_verify "$stack" "$sql"; then
        overall=1
    fi
}

run_stack nextcloud
run_stack wordpress

# Retention: only files owned by this job (verified .sql.gz and any leftover
# uncompressed .sql), only direct children of BACKUP_DIR, older than N hours.
cutoff_minutes=$((RETENTION_HOURS * 60))
if ! find "$BACKUP_DIR" -maxdepth 1 -type f \
    \( -name '*_db_backup_*.sql.gz' -o -name '*_db_backup_*.sql' \) \
    -mmin +"$cutoff_minutes" -delete; then
    alert "retention cleanup failed in $BACKUP_DIR"
    overall=1
fi

if [ "$overall" -ne 0 ]; then
    exit 1
fi
echo "Backup job OK: nextcloud + wordpress verified dumps in $BACKUP_DIR (retention ${RETENTION_HOURS}h)"
