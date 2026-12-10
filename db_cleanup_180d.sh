#!/bin/bash
# ============================================
# MANUAL DATABASE CLEANUP - deletes data OLDER THAN 180 DAYS
# This does NOT run automatically / on a schedule. Run it by hand
# whenever you want to reclaim disk space, e.g.:
#   ./db_cleanup_180d.sh
#
# This is separate from the 1-year Zabbix housekeeping retention
# (scripts/retention_setup.py). That keeps data for up to 1 year
# automatically in the background. THIS script lets you go further
# and purge anything older than 180 days on demand, right now.
# ============================================
set -e

DAYS="${1:-180}"

echo "============================================"
echo "  DATABASE CLEANUP - delete data older than ${DAYS} days"
echo "  $(date)"
echo "============================================"
echo ""
echo "This will PERMANENTLY delete:"
echo "  - Zabbix Postgres: history/history_uint/history_str/history_text/history_log"
echo "    and trends/trends_uint tables, rows older than ${DAYS} days"
echo "  - VictoriaMetrics: all metric samples older than ${DAYS} days"
echo ""
read -p "Continue? (y/N): " confirm
if [ "$confirm" != "y" ] && [ "$confirm" != "Y" ]; then
    echo "Cleanup cancelled."
    exit 0
fi

echo ""
echo "[1/2] Cleaning Zabbix PostgreSQL (older than ${DAYS} days)..."

# Compute the cutoff (unix epoch) in bash so the SQL below is a plain,
# easy-to-audit constant -- no fragile in-SQL variable substitution.
CUTOFF_EPOCH=$(docker exec -i zabbix-postgres psql -U zabbix -d zabbix -t -A -c \
  "SELECT extract(epoch from now() - interval '${DAYS} days')::bigint;")

echo "  - Cutoff: rows with clock < ${CUTOFF_EPOCH} ($(date -u -d "@${CUTOFF_EPOCH}" 2>/dev/null || date -u -r "${CUTOFF_EPOCH}") UTC) will be deleted"

docker exec -i zabbix-postgres psql -U zabbix -d zabbix <<EOSQL
DELETE FROM history      WHERE clock < ${CUTOFF_EPOCH};
DELETE FROM history_uint WHERE clock < ${CUTOFF_EPOCH};
DELETE FROM history_str  WHERE clock < ${CUTOFF_EPOCH};
DELETE FROM history_text WHERE clock < ${CUTOFF_EPOCH};
DELETE FROM history_log  WHERE clock < ${CUTOFF_EPOCH};
DELETE FROM trends       WHERE clock < ${CUTOFF_EPOCH};
DELETE FROM trends_uint  WHERE clock < ${CUTOFF_EPOCH};
EOSQL

echo "  - Postgres rows deleted. Reclaiming disk space (VACUUM, can take a while)..."
docker exec -i zabbix-postgres psql -U zabbix -d zabbix -c \
  "VACUUM (ANALYZE) history, history_uint, history_str, history_text, history_log, trends, trends_uint;"
echo "  - Postgres cleanup done."

echo ""
echo "[2/2] Cleaning VictoriaMetrics (older than ${DAYS} days)..."

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ -f "$SCRIPT_DIR/.env" ] && set -a && source "$SCRIPT_DIR/.env" && set +a

if [ -z "$VM_DELETE_AUTH_KEY" ]; then
    echo "  - WARNING: VM_DELETE_AUTH_KEY not set in .env -- skipping VictoriaMetrics"
    echo "    cleanup (VictoriaMetrics's -deleteAuthKey flag will reject the request"
    echo "    without it). Run ./generate_secrets.sh, redeploy, and re-run this script."
else
    # VictoriaMetrics's port 8428 is NOT published to the host (security
    # hardening), so we reach it via `docker exec` into its own container,
    # which can always talk to its own localhost:8428.
    CUTOFF_ISO=$(date -u -d "-${DAYS} days" +"%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || date -u -v-${DAYS}d +"%Y-%m-%dT%H:%M:%SZ")

    docker exec victoriametrics wget -qO- --post-data='' \
      "http://127.0.0.1:8428/api/v1/admin/tsdb/delete_series?match[]=%7B__name__!%3D%22%22%7D&start=1970-01-01T00:00:00Z&end=${CUTOFF_ISO}&authKey=${VM_DELETE_AUTH_KEY}" \
      && echo "  - VictoriaMetrics: series data before ${CUTOFF_ISO} marked deleted." \
      || echo "  - WARNING: VictoriaMetrics delete request failed. Check 'docker logs victoriametrics'."

    echo "  - Note: VictoriaMetrics doesn't reclaim disk immediately -- triggering a forced merge..."
    docker exec victoriametrics wget -qO- --post-data='' "http://127.0.0.1:8428/internal/force_merge" \
      && echo "  - Forced merge triggered (disk space frees up as it completes in the background)." \
      || echo "  - WARNING: could not trigger force_merge, see 'docker logs victoriametrics'."
fi

echo ""
echo "============================================"
echo "  CLEANUP COMPLETE"
echo "============================================"
