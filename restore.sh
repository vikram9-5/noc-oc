#!/bin/bash
# ============================================
# ZABBIX STACK RESTORE SCRIPT
# Usage: ./restore.sh /path/to/backup/folder
# ============================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Source environment variables
if [ -f "$SCRIPT_DIR/.env" ]; then
    set -a
    # shellcheck source=.env
    source "$SCRIPT_DIR/.env"
    set +a
fi

GLPI_DB_PASS="${GLPI_DB_PASSWORD:-glpi_password}"

# BUG FIX (production audit): match backup.sh's volume-name resolution --
# these were bare names here ("grafana_data") which usually do NOT match
# the actual compose-managed volume ("<project>_grafana_data"), so restores
# were silently writing into a throwaway volume instead of the real one.
COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-$(basename "$SCRIPT_DIR" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9_-]//g')}"
V() { echo "${COMPOSE_PROJECT_NAME}_$1"; }

# Use docker compose v2 if available
if docker compose version >/dev/null 2>&1; then
    COMPOSE="docker compose"
else
    COMPOSE="docker-compose"
fi

# Check if backup directory is provided
if [ -z "${1:-}" ]; then
    echo "============================================"
    echo "  ZABBIX STACK RESTORE"
    echo "============================================"
    echo ""
    echo "Usage: $0 /path/to/backup/folder"
    echo ""
    echo "Available backups:"
    ls -lh /root/ | grep zabbix-backup || echo "No backups found in /root/"
    echo ""
    exit 1
fi

BACKUP_DIR="$1"

if [ ! -d "$BACKUP_DIR" ]; then
    echo "ERROR: Backup directory not found: $BACKUP_DIR"
    exit 1
fi

echo "============================================"
echo "  ZABBIX STACK RESTORE"
echo "  $(date)"
echo "============================================"
echo ""
echo "Backup source: $BACKUP_DIR"
echo ""
echo "Contents:"
ls -lh "$BACKUP_DIR"
echo ""
read -rp "This will OVERWRITE existing data. Continue? (y/N): " confirm
if [ "$confirm" != "y" ] && [ "$confirm" != "Y" ]; then
    echo "Restore cancelled."
    exit 0
fi

echo ""
echo "Starting restore..."
echo ""

# 1. Stop all containers
echo "[1/9] Stopping all containers..."
cd "$SCRIPT_DIR"
$COMPOSE down 2>/dev/null || true
sleep 5

# 2. Restore config files (nginx, docker-compose, SSL, etc.)
echo "[2/9] Restoring config files..."
if [ -d "$BACKUP_DIR/zabbix-stack-files" ]; then
    cp -r "$SCRIPT_DIR" "${SCRIPT_DIR}.old.$(date +%Y%m%d_%H%M%S)" 2>/dev/null || true
    cp -r "$BACKUP_DIR/zabbix-stack-files/." "$SCRIPT_DIR/"
    echo "  - Config files restored"
else
    echo "  - WARNING: zabbix-stack-files not found in backup"
fi

# 3. Start database containers first
echo "[3/9] Starting database containers..."
$COMPOSE up -d postgres glpi-mariadb
echo "  - Waiting 30 seconds for databases to initialize..."
sleep 30

# 4. Restore PostgreSQL (Zabbix database)
echo "[4/9] Restoring Zabbix PostgreSQL database..."
if [ -f "$BACKUP_DIR/zabbix_postgres_backup.sql.gz" ]; then
    docker exec zabbix-postgres psql -U zabbix -c \
        "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" 2>/dev/null || true
    gunzip -c "$BACKUP_DIR/zabbix_postgres_backup.sql.gz" | \
        docker exec -i zabbix-postgres psql -U zabbix zabbix
    echo "  - PostgreSQL database restored"
else
    echo "  - WARNING: PostgreSQL backup not found"
fi

# 5. Restore MariaDB (GLPI database)
echo "[5/9] Restoring GLPI MariaDB database..."
if [ -f "$BACKUP_DIR/glpi_mariadb_backup.sql.gz" ]; then
    gunzip -c "$BACKUP_DIR/glpi_mariadb_backup.sql.gz" | \
        docker exec -i glpi-mariadb mysql -u"${GLPI_USER:-glpi}" -p"${GLPI_DB_PASS}" glpi
    echo "  - MariaDB database restored"
else
    echo "  - WARNING: MariaDB backup not found"
fi

# 6. Restore Grafana data
echo "[6/9] Restoring Grafana data..."
if [ -f "$BACKUP_DIR/grafana_data.tar.gz" ]; then
    docker run --rm \
        -v "$(V grafana_data)":/data \
        -v "$BACKUP_DIR":/backup \
        alpine sh -c "rm -rf /data/* && tar xzf /backup/grafana_data.tar.gz -C /data"
    echo "  - Grafana data restored"
else
    echo "  - WARNING: Grafana backup not found"
fi

# 7. Restore VictoriaMetrics data
echo "[7/9] Restoring VictoriaMetrics data..."
if [ -f "$BACKUP_DIR/victoriametrics_data.tar.gz" ]; then
    docker run --rm \
        -v "$(V victoriametrics_data)":/data \
        -v "$BACKUP_DIR":/backup \
        alpine sh -c "rm -rf /data/* && tar xzf /backup/victoriametrics_data.tar.gz -C /data"
    echo "  - VictoriaMetrics data restored"
else
    echo "  - WARNING: VictoriaMetrics backup not found"
fi

# 8. Restore GLPI files
echo "[8/9] Restoring GLPI files..."
if [ -f "$BACKUP_DIR/glpi_data.tar.gz" ]; then
    docker run --rm -v "$(V glpi_data)":/data -v "$BACKUP_DIR":/backup \
        alpine sh -c "rm -rf /data/* && tar xzf /backup/glpi_data.tar.gz -C /data"
    echo "  - GLPI data restored"
fi

# 8b. Restore Customer Portal data (was previously missing from restore.sh
#     even though backup.sh now creates portal_data.tar.gz)
echo "[8b/9] Restoring Customer Portal data..."
if [ -f "$BACKUP_DIR/portal_data.tar.gz" ]; then
    docker run --rm -v "$(V portal_data)":/data -v "$BACKUP_DIR":/backup \
        alpine sh -c "rm -rf /data/* && tar xzf /backup/portal_data.tar.gz -C /data"
    echo "  - Customer Portal data restored"
else
    echo "  - NOTE: portal_data.tar.gz not in this backup (older backup, or portal wasn't deployed yet)"
fi

# 9. Start all services
echo "[9/9] Starting all services..."
$COMPOSE up -d
echo "  - Waiting 30 seconds for services to start..."
sleep 30

echo ""
echo "============================================"
echo "  RESTORE COMPLETE"
echo "============================================"
echo ""
echo "Container Status:"
$COMPOSE ps
echo ""
echo "Testing Services:"
SERVER_IP="${SERVER_IP:-localhost}"
echo -n "  Zabbix:  "; curl -k -s -o /dev/null -w "%{http_code}" "https://${SERVER_IP}/zabbix/" 2>/dev/null || echo "FAIL"
echo ""
echo -n "  Grafana: "; curl -k -s -o /dev/null -w "%{http_code}" "https://${SERVER_IP}/grafana/" 2>/dev/null || echo "FAIL"
echo ""
echo -n "  GLPI:    "; curl -k -s -o /dev/null -w "%{http_code}" "https://${SERVER_IP}/glpi/" 2>/dev/null || echo "FAIL"
echo ""
echo ""
echo "============================================"
echo "  Access URLs:"
echo "  - Zabbix:  https://${SERVER_IP}/zabbix/"
echo "  - Grafana: https://${SERVER_IP}/grafana/"
echo "  - GLPI:    https://${SERVER_IP}/glpi/"
echo "============================================"
