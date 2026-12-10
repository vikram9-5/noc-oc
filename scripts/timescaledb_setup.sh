#!/bin/bash
# ============================================
# Converts Zabbix's history/trends tables into TimescaleDB hypertables
# with compression + native retention. See scripts/timescaledb_setup.sql
# for the full explanation.
#
# MUST run AFTER zabbix-server has created its schema (i.e. after its
# first successful startup) -- deploy.sh calls this automatically at the
# right point. Safe to re-run any time (every step is if-not-exists).
#
# Usage: ./scripts/timescaledb_setup.sh
# ============================================
set -e

cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ -f .env ] && set -a && source .env && set +a

HISTORY_DAYS="${HISTORY_RETENTION_DAYS:-365}"
TRENDS_DAYS="${TRENDS_RETENTION_DAYS:-365}"

echo "============================================"
echo "  TimescaleDB optimization for Zabbix tables"
echo "  history retention: ${HISTORY_DAYS}d | trends retention: ${TRENDS_DAYS}d"
echo "============================================"

if ! docker exec zabbix-postgres pg_isready -U zabbix >/dev/null 2>&1; then
    echo "ERROR: zabbix-postgres is not up/ready. Start the stack first."
    exit 1
fi

# Confirm the Zabbix schema actually exists yet (this script must run
# AFTER zabbix-server's first startup, not before).
TABLE_COUNT=$(docker exec -i zabbix-postgres psql -U zabbix -d zabbix -t -A -c \
  "SELECT count(*) FROM information_schema.tables WHERE table_name = 'history';")
if [ "$TABLE_COUNT" != "1" ]; then
    echo "ERROR: 'history' table doesn't exist yet -- Zabbix hasn't finished creating its"
    echo "       schema. Wait for zabbix-server to finish starting, then re-run this script."
    exit 1
fi

# Substitute retention-day placeholders and pipe straight into psql.
sed -e "s/__HISTORY_DAYS__/${HISTORY_DAYS}/g" -e "s/__TRENDS_DAYS__/${TRENDS_DAYS}/g" \
    scripts/timescaledb_setup.sql | docker exec -i zabbix-postgres psql -U zabbix -d zabbix -v ON_ERROR_STOP=1

echo ""
echo "============================================"
echo "  Done. Hypertable/compression status printed above."
echo "  (First run on a table with existing data can take a while -- that's"
echo "   the migrate_data step moving existing rows into chunks.)"
echo "============================================"
