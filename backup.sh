#!/bin/bash
# ============================================
# ZABBIX STACK BACKUP SCRIPT
# Usage: ./backup.sh
# ============================================
set -euo pipefail

# Source environment variables
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$SCRIPT_DIR/.env" ]; then
    # Export all non-commented variables from .env
    set -a
    # shellcheck source=.env
    source "$SCRIPT_DIR/.env"
    set +a
fi

BACKUP_DIR="/root/zabbix-backup-$(date +%Y%m%d_%H%M%S)"
BACKUP_ERRORS=0
mkdir -p "$BACKUP_DIR"

echo "============================================"
echo "  ZABBIX STACK BACKUP"
echo "  $(date)"
echo "============================================"
echo ""

# BUG FIX (production audit): the volume mounts below used to mix
# project-prefixed names ("zabbix-stack_grafana_data") with bare names
# ("victoriametrics_data", "glpi_data") inconsistently. `docker run -v
# <name>:/data` SILENTLY CREATES an empty volume if <name> doesn't exist
# instead of failing, so whichever form was wrong was backing up nothing
# -- with no error printed. Compute the actual compose project prefix
# once, here, and use it everywhere below.
COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-$(basename "$SCRIPT_DIR" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9_-]//g')}"
V() { echo "${COMPOSE_PROJECT_NAME}_$1"; }  # V grafana_data -> zabbix-stack_grafana_data

# Sanity check: warn (don't fail the whole backup) if a volume we're about
# to mount doesn't actually exist yet under the computed name.
check_vol() {
    docker volume inspect "$1" >/dev/null 2>&1 || \
        echo "  - WARNING: volume '$1' not found -- backup for it will be EMPTY. Check COMPOSE_PROJECT_NAME."
}

# Use docker compose v2 if available
if docker compose version >/dev/null 2>&1; then
    COMPOSE="docker compose"
else
    COMPOSE="docker-compose"
fi

cd "$SCRIPT_DIR"

# 1. Backup all config files and docker-compose
echo "[1/8] Backing up config files..."
cp -r "$SCRIPT_DIR" "$BACKUP_DIR/zabbix-stack-files"

# 2. Backup PostgreSQL (Zabbix database)
echo "[2/8] Backing up Zabbix PostgreSQL database..."
docker exec zabbix-postgres pg_dump -U zabbix zabbix | gzip > "$BACKUP_DIR/zabbix_postgres_backup.sql.gz"
# RAG knowledge store (pgvector). Rebuildable by re-running rag_indexer.py,
# but that takes ~1 h of CPU, so keep a copy. Skipped if not created yet.
# RAG_DB_NAME (.env) is the live one, e.g. rag_gemma after a model switch.
RAG_DB="${RAG_DB_NAME:-rag}"
if docker exec zabbix-postgres psql -U zabbix -d zabbix -Atc "SELECT 1 FROM pg_database WHERE datname='$RAG_DB'" | grep -q 1; then
    docker exec zabbix-postgres pg_dump -U zabbix "$RAG_DB" | gzip > "$BACKUP_DIR/rag_postgres_backup.sql.gz"
fi

# 3. Backup MariaDB (GLPI database)
# BUG FIX (production audit): this used to pipe mysqldump straight into gzip
# with stderr thrown away (2>/dev/null) and no check on the result -- an
# intermittent auth hiccup against glpi-mariadb (observed once in its
# container logs as "Access denied for user 'glpi'@'localhost'", not
# reproducible on demand) silently produced a 20-byte, effectively-empty
# .sql.gz while every other backup step, and the final "BACKUP COMPLETE"
# banner, reported success. GLPI holds this stack's ticket/customer data --
# a silently-empty backup of it is the worst kind of failure to have. Retry
# once, then size-check the actual output before declaring success.
echo "[3/8] Backing up GLPI MariaDB database..."
GLPI_DB_PASS="${GLPI_DB_PASSWORD:-glpi_password}"
glpi_dump_ok=0
for attempt in 1 2; do
    if docker exec glpi-mariadb mysqldump -u"${GLPI_USER:-glpi}" -p"${GLPI_DB_PASS}" glpi \
            2>"$BACKUP_DIR/glpi_mariadb_backup.err" | gzip > "$BACKUP_DIR/glpi_mariadb_backup.sql.gz"; then
        dump_size=$(stat -c%s "$BACKUP_DIR/glpi_mariadb_backup.sql.gz" 2>/dev/null || echo 0)
        if [ "$dump_size" -gt 1000 ]; then
            glpi_dump_ok=1
            rm -f "$BACKUP_DIR/glpi_mariadb_backup.err"
            break
        fi
        echo "  - WARNING: attempt $attempt produced a ${dump_size}-byte GLPI dump (too small to be real) -- $( [ "$attempt" -eq 1 ] && echo "retrying" || echo "giving up")."
        sleep 3
    else
        echo "  - WARNING: mysqldump attempt $attempt exited non-zero -- $( [ "$attempt" -eq 1 ] && echo "retrying" || echo "giving up")."
        sleep 3
    fi
done
if [ "$glpi_dump_ok" -ne 1 ]; then
    echo "  - !! GLPI DATABASE BACKUP FAILED -- see $BACKUP_DIR/glpi_mariadb_backup.err and glpi_mariadb_backup.sql.gz (unreliable). Investigate before relying on this backup."
fi

# 4. Backup Grafana data
echo "[4/8] Backing up Grafana data..."
check_vol "$(V grafana_data)"
docker run --rm \
    -v "$(V grafana_data)":/data \
    -v "$BACKUP_DIR":/backup \
    alpine tar czf /backup/grafana_data.tar.gz -C /data .

# 5. Backup VictoriaMetrics data via snapshot API (safe, consistent backup)
echo "[5/8] Backing up VictoriaMetrics data (snapshot)..."
VM_HOST="victoriametrics"
SNAP_RESP=$(docker exec victoriametrics wget -q -O- "http://127.0.0.1:8428/snapshot/create" 2>/dev/null || true)
SNAP_NAME=$(echo "$SNAP_RESP" | grep -o '"snapshot":"[^"]*"' | cut -d'"' -f4 || true)

if [ -n "$SNAP_NAME" ]; then
    echo "  - Snapshot created: $SNAP_NAME"
    docker run --rm \
        -v "$(V victoriametrics_data)":/data \
        -v "$BACKUP_DIR":/backup \
        alpine tar czhf /backup/victoriametrics_data.tar.gz -C /data/snapshots/"$SNAP_NAME" .
    # -h is required: a VM snapshot is a tree of symlinks into the data dir,
    # and without it the archive held only the links (294 bytes, nothing
    # restorable -- found 2026-10-16).
    VM_BYTES=$(stat -c %s "$BACKUP_DIR/victoriametrics_data.tar.gz" 2>/dev/null || echo 0)
    if [ "$VM_BYTES" -lt 1048576 ]; then
        echo "  - ERROR: VictoriaMetrics archive is only ${VM_BYTES} bytes -- backup is NOT usable"
        BACKUP_ERRORS=$((BACKUP_ERRORS + 1))
    fi
    # Clean up the snapshot
    docker exec victoriametrics wget -q -O- "http://127.0.0.1:8428/snapshot/delete?snapshot=$SNAP_NAME" >/dev/null 2>&1 || true
    echo "  - VictoriaMetrics snapshot archived and deleted"
else
    echo "  - WARNING: Could not create VM snapshot, falling back to raw volume backup"
    docker run --rm \
        -v "$(V victoriametrics_data)":/data \
        -v "$BACKUP_DIR":/backup \
        alpine tar czf /backup/victoriametrics_data.tar.gz -C /data .
fi

# 6. Backup GLPI files
echo "[6/8] Backing up GLPI files..."
check_vol "$(V glpi_data)"
docker run --rm -v "$(V glpi_data)":/data -v "$BACKUP_DIR":/backup \
    alpine tar czf /backup/glpi_data.tar.gz -C /data . 2>/dev/null \
    || echo "  - glpi_data volume not found, skipping"

# 6b. Backup Customer Portal data (SQLite DB: users, tenants, sessions)
echo "[6b/8] Backing up Customer Portal data..."
check_vol "$(V portal_data)"
docker run --rm -v "$(V portal_data)":/data -v "$BACKUP_DIR":/backup \
    alpine tar czf /backup/portal_data.tar.gz -C /data . 2>/dev/null \
    || echo "  - portal_data volume not found, skipping"

# 7. List all Docker volumes for reference
echo "[7/8] Listing Docker volumes..."
docker volume ls | grep -E "zabbix|glpi|grafana|victoria" > "$BACKUP_DIR/docker_volumes_list.txt"

# 8. Save container info
echo "[8/8] Saving container info..."
docker ps -a > "$BACKUP_DIR/docker_containers.txt"
docker images > "$BACKUP_DIR/docker_images.txt"

echo ""
echo "============================================"
echo "  BACKUP COMPLETE"
echo "============================================"
echo "Location: $BACKUP_DIR"
echo ""
ls -lh "$BACKUP_DIR"
echo ""
echo "Total size: $(du -sh "$BACKUP_DIR" | cut -f1)"
echo "============================================"

# Rotate old backups so this doesn't silently fill the disk over time.
RETAIN_DAYS="${BACKUP_RETENTION_DAYS:-14}"
echo ""
echo "Rotating backups older than ${RETAIN_DAYS} days..."
find /root -maxdepth 1 -type d -name "zabbix-backup-*" -mtime +"${RETAIN_DAYS}" -print -exec rm -rf {} \;
echo "Rotation done. Remaining backups:"
ls -1d /root/zabbix-backup-* 2>/dev/null || echo "  (none)"
echo "============================================"

if [ "$BACKUP_ERRORS" -gt 0 ]; then
    echo "BACKUP FINISHED WITH $BACKUP_ERRORS ERROR(S) -- see above"
    exit 1
fi
