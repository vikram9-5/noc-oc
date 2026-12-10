#!/usr/bin/env python3
"""
Sets Zabbix's OWN database retention (housekeeping) via the API.

Why the API and not raw SQL: Zabbix's housekeeper process itself deletes
old rows in the background based on these settings, safely (it respects
foreign keys between events/problems/tags). Writing SQL DELETEs directly
against history/trends for "retention" would fight the housekeeper.
(The separate db_cleanup_180d.sh script is for the manual/on-demand
180-day purge the user asked for, which IS a raw SQL job.)

Defaults to 365 days (1 year) for history, trends and events. Override
with env vars: HISTORY_RETENTION_DAYS, TRENDS_RETENTION_DAYS, EVENTS_RETENTION_DAYS.

hk_history_global / hk_trends_global = 1 means this OVERRIDES any
per-item "history"/"trends" values set in Zabbix items -- otherwise a
per-item override could keep data (or delete it) sooner than 1 year.
"""

import os
from zbx_client import get_client, logger

HISTORY_DAYS = os.environ.get('HISTORY_RETENTION_DAYS', '365')
TRENDS_DAYS = os.environ.get('TRENDS_RETENTION_DAYS', '365')
EVENTS_DAYS = os.environ.get('EVENTS_RETENTION_DAYS', '365')
# history/trends are TimescaleDB hypertables (scripts/timescaledb_setup.sh)
# whose own retention policy drops whole chunks at the same age. Leave the
# Zabbix housekeeper off for them -- it would otherwise DELETE the same rows
# one by one, from compressed chunks. Set to 'false' without TimescaleDB.
TIMESCALE_RETENTION = os.environ.get('TIMESCALEDB_RETENTION', 'true').lower() == 'true'
HK_DATA_MODE = '0' if TIMESCALE_RETENTION else '1'


def main():
    client = get_client()

    params = {
        # Numeric/text/log history (raw values)
        'hk_history_mode': HK_DATA_MODE,
        'hk_history_global': '1',
        'hk_history': f'{HISTORY_DAYS}d',

        # Hourly trends (aggregated numeric history)
        'hk_trends_mode': HK_DATA_MODE,
        'hk_trends_global': '1',
        'hk_trends': f'{TRENDS_DAYS}d',

        # Problem/event log retention
        'hk_events_mode': '1',
        'hk_events_trigger': f'{EVENTS_DAYS}d',
        'hk_events_internal': f'{EVENTS_DAYS}d',
        'hk_events_discovery': f'{EVENTS_DAYS}d',
        'hk_events_autoreg': f'{EVENTS_DAYS}d',
    }

    logger.info(f"Setting Zabbix housekeeping: history={HISTORY_DAYS}d, "
                f"trends={TRENDS_DAYS}d, events={EVENTS_DAYS}d (global override ON; history/trends "
                f"deleted by {'TimescaleDB retention policy' if TIMESCALE_RETENTION else 'Zabbix housekeeper'})")

    client.call('housekeeping.update', params)
    logger.info("Housekeeping/retention updated successfully. "
                "Zabbix's housekeeper will purge anything older than this on its next run.")


if __name__ == '__main__':
    main()
