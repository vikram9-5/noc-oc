#!/usr/bin/env python3
"""
Read-only queries against the Zabbix Postgres/TimescaleDB database, used to
give the LLM concrete metric history and recurrence context instead of just
the trigger name. Only ever issues SELECTs -- this is the first direct-DB
access path in the stack (everything else goes through the Zabbix API), kept
deliberately narrow in scope.
"""

import logging
from typing import Any, Dict, List, Optional

import psycopg2

from config import (
    ZABBIX_DB_HOST, ZABBIX_DB_PORT, ZABBIX_DB_NAME,
    ZABBIX_DB_USER, ZABBIX_DB_PASSWORD,
    RCA_HISTORY_LOOKBACK_HOURS, RCA_PAST_PROBLEMS_DAYS, RCA_TRIGGER_COOLDOWN_HOURS,
)

logger = logging.getLogger(__name__)

# Zabbix item.value_type -> history table holding that item's raw values.
# (2 == log is intentionally left out: log lines aren't useful trend context.)
_HISTORY_TABLE_BY_VALUE_TYPE = {
    0: 'history',       # float
    3: 'history_uint',  # unsigned int
}


def _connect():
    return psycopg2.connect(
        host=ZABBIX_DB_HOST,
        port=ZABBIX_DB_PORT,
        dbname=ZABBIX_DB_NAME,
        user=ZABBIX_DB_USER,
        password=ZABBIX_DB_PASSWORD,
        connect_timeout=5,
    )


def get_recent_history(item_id: str, value_type: int) -> List[Dict[str, Any]]:
    """Raw values for one item over the last RCA_HISTORY_LOOKBACK_HOURS,
    oldest first. Empty list for non-numeric items or on any DB error --
    the RCA pipeline degrades gracefully without this context."""
    table = _HISTORY_TABLE_BY_VALUE_TYPE.get(value_type)
    if table is None:
        return []

    query = (
        f"SELECT clock, value FROM {table} "
        f"WHERE itemid = %s AND clock >= extract(epoch FROM now() - %s * interval '1 hour') "
        f"ORDER BY clock ASC"
    )
    try:
        with _connect() as conn, conn.cursor() as cur:
            cur.execute(query, (item_id, RCA_HISTORY_LOOKBACK_HOURS))
            rows = cur.fetchall()
        return [{'clock': int(r[0]), 'value': r[1]} for r in rows]
    except Exception as e:
        logger.warning(f"get_recent_history failed for item {item_id}: {e}")
        return []


def get_past_occurrences(trigger_id: str) -> Optional[Dict[str, Any]]:
    """How often this exact trigger has fired in the last RCA_PAST_PROBLEMS_DAYS
    -- tells the LLM whether this is a one-off or a recurring/flapping issue.
    Returns None on any DB error."""
    query = (
        "SELECT count(*), min(clock), max(clock) FROM problem "
        "WHERE objectid = %s AND clock >= extract(epoch FROM now() - %s * interval '1 day')"
    )
    try:
        with _connect() as conn, conn.cursor() as cur:
            cur.execute(query, (trigger_id, RCA_PAST_PROBLEMS_DAYS))
            count, first_seen, last_seen = cur.fetchone()
        return {
            'count': count,
            'first_seen': int(first_seen) if first_seen else None,
            'last_seen': int(last_seen) if last_seen else None,
            'lookback_days': RCA_PAST_PROBLEMS_DAYS,
        }
    except Exception as e:
        logger.warning(f"get_past_occurrences failed for trigger {trigger_id}: {e}")
        return None


REUSED_MARKER = '[RCA-Bot] (reused'


def get_recent_rca(trigger_id: str) -> Optional[Dict[str, Any]]:
    """The newest LLM-written RCA message on any event of this trigger within
    RCA_TRIGGER_COOLDOWN_HOURS (reused copies don't count, so the original
    analysis is what gets carried forward). None if there isn't one, the
    cooldown is disabled, or on any DB error -- the caller then just runs
    the LLM as usual."""
    if RCA_TRIGGER_COOLDOWN_HOURS <= 0:
        return None
    query = (
        "SELECT a.eventid, a.clock, a.message FROM acknowledges a "
        "JOIN events e ON e.eventid = a.eventid "
        "WHERE e.source = 0 AND e.object = 0 AND e.objectid = %s "
        "AND a.clock >= extract(epoch FROM now() - %s * interval '1 hour') "
        "AND a.message LIKE '[RCA-Bot]%%' AND a.message NOT LIKE %s "
        "ORDER BY a.clock DESC LIMIT 1"
    )
    try:
        with _connect() as conn, conn.cursor() as cur:
            cur.execute(query, (trigger_id, RCA_TRIGGER_COOLDOWN_HOURS, REUSED_MARKER + '%'))
            row = cur.fetchone()
        if not row:
            return None
        return {'eventid': str(row[0]), 'clock': int(row[1]), 'message': row[2]}
    except Exception as e:
        logger.warning(f"get_recent_rca failed for trigger {trigger_id}: {e}")
        return None
