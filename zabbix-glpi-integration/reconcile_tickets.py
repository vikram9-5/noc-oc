#!/usr/bin/env python3
"""
Zabbix <-> GLPI ticket reconciler (hourly cron, see crontab).

The webhook closes a ticket when Zabbix sends a RECOVERY. Some problems end
without one, so their tickets stayed open forever (40 found on 2026-10-16):
  - the trigger was deleted (template unlinked, LLD entity lost, orphan
    cleanup in zabbix_orphan_template_cleanup.py) -> no recovery is sent
  - the recovery was lost (webhook down, GLPI down during the close)
  - the ticket was closed by hand in GLPI, but the mapping stayed 'open'

For every 'open' mapping older than --grace-minutes:
  * Zabbix problem still active      -> leave it
  * GLPI ticket already solved/closed -> mark the mapping closed (no GLPI write)
  * Zabbix problem gone               -> add a solution and close the GLPI
    ticket, mark the mapping closed

Safety: if the Zabbix problem list can't be read, nothing is closed.
Usage:  docker exec glpi-webhook python /app/reconcile_tickets.py [--dry-run]
"""
import argparse
import logging
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import LOG_LEVEL, LOG_FORMAT, GLPI_STATUS
from glpi_client import GLPIClient
from zabbix_client import ZabbixClient
from database import (
    init_database, get_open_tickets, claim_ticket_for_closure,
    revert_closing, close_ticket_mapping,
)

logging.basicConfig(level=getattr(logging, LOG_LEVEL), format=LOG_FORMAT)
logger = logging.getLogger(__name__)

# Refuse to auto-close more than this many tickets in one run unless
# --max-close is raised: a sudden mass close usually means a bad Zabbix read.
DEFAULT_MAX_CLOSE = 50


def _event_status(zbx, event_ids):
    """Return ({eventid: 'open'}, {eventid: event}) or (None, None) on API error."""
    problems = zbx._api_request('problem.get', {'output': ['eventid'], 'eventids': event_ids})
    if problems is None:
        return None, None
    events = zbx._api_request('event.get', {'output': ['eventid', 'r_eventid', 'objectid'],
                                            'eventids': event_ids, 'source': 0, 'object': 0})
    if events is None:
        return None, None
    return {p['eventid']: 'open' for p in problems}, {e['eventid']: e for e in events}


def _reason(event, trigger_exists):
    if event is None:
        return 'the Zabbix event no longer exists (housekept or host deleted)'
    if not trigger_exists:
        return 'the Zabbix trigger was deleted (template unlinked / discovery lost), so no recovery could be sent'
    if event.get('r_eventid', '0') != '0':
        return f"Zabbix resolved the problem (recovery event {event['r_eventid']}) but the recovery notification never closed this ticket"
    return 'the problem was closed in Zabbix without a recovery event'


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('--dry-run', action='store_true', help='report only, change nothing')
    ap.add_argument('--grace-minutes', type=int, default=15,
                    help='skip mappings touched more recently than this (default 15)')
    ap.add_argument('--max-close', type=int, default=DEFAULT_MAX_CLOSE)
    args = ap.parse_args()

    init_database()
    cutoff = datetime.utcnow() - timedelta(minutes=args.grace_minutes)
    mappings = [m for m in get_open_tickets()
                if datetime.fromisoformat(m['updated_at'] or m['created_at']) < cutoff]
    logger.info(f"{len(mappings)} open mapping(s) older than {args.grace_minutes}m")
    if not mappings:
        return 0

    with ZabbixClient() as zbx:
        open_events, events = _event_status(zbx, [m['zabbix_event_id'] for m in mappings])
        if open_events is None:
            logger.error('Could not read problems from Zabbix -- aborting, nothing closed')
            return 1
        trigger_ids = list({e['objectid'] for e in events.values()})
        triggers = zbx._api_request('trigger.get', {'output': ['triggerid'], 'triggerids': trigger_ids}) if trigger_ids else []
        # A recurrence inside the webhook's dedup cooldown is attached to the
        # existing ticket under a NEW event id, so the mapped event can be
        # resolved while the same trigger is firing again -- keep those open.
        refiring = zbx._api_request('problem.get', {'output': ['objectid'], 'objectids': trigger_ids,
                                                    'source': 0, 'object': 0}) if trigger_ids else []
        if triggers is None or refiring is None:
            logger.error('Could not read triggers/problems from Zabbix -- aborting, nothing closed')
            return 1
    existing_triggers = {t['triggerid'] for t in triggers}
    firing_triggers = {p['objectid'] for p in refiring}

    stale = [m for m in mappings if m['zabbix_event_id'] not in open_events
             and (events.get(m['zabbix_event_id']) or {}).get('objectid') not in firing_triggers]
    rearmed = sum(1 for m in mappings if m['zabbix_event_id'] not in open_events) - len(stale)
    if rearmed:
        logger.info(f"{rearmed} mapping(s) kept open: their trigger is firing again under a newer event")
    logger.info(f"{len(mappings) - len(stale)} still active in Zabbix, {len(stale)} stale")
    if len(stale) > args.max_close and not args.dry_run:
        logger.error(f"{len(stale)} stale tickets > --max-close {args.max_close}; refusing (check Zabbix, "
                     f"then re-run with --max-close {len(stale)})")
        return 1

    closed = synced = failed = 0
    with GLPIClient() as glpi:
        for m in stale:
            tid = m['glpi_ticket_id']
            ev = events.get(m['zabbix_event_id'])
            ticket = glpi.get_ticket(tid)
            if ticket is None:
                logger.warning(f"#{tid}: could not read GLPI ticket, skipped")
                failed += 1
                continue
            if int(ticket.get('status', 0)) in (GLPI_STATUS['SOLVED'], GLPI_STATUS['CLOSED']) or ticket.get('is_deleted'):
                logger.info(f"#{tid}: already solved/closed in GLPI -> mapping closed")
                if not args.dry_run:
                    close_ticket_mapping(glpi_ticket_id=tid, recovery_event_id=(ev or {}).get('r_eventid'))
                synced += 1
                continue

            reason = _reason(ev, ev is not None and ev['objectid'] in existing_triggers)
            logger.info(f"#{tid} {m['host_name']} / {m['trigger_name'][:60]}: {reason}")
            if args.dry_run:
                closed += 1
                continue
            claim = claim_ticket_for_closure(zabbix_event_id=m['zabbix_event_id'])
            if not claim:
                continue  # the webhook closed it meanwhile
            solution = ("<h3>Closed by Zabbix-GLPI reconciler</h3>"
                        f"<p>This ticket was still open although its Zabbix problem (event {m['zabbix_event_id']}) "
                        f"is no longer active: {reason}.</p>"
                        "<p>If the issue is still present, reopen this ticket.</p>")
            if glpi.close_ticket(tid, solution):
                close_ticket_mapping(zabbix_event_id=m['zabbix_event_id'], recovery_event_id=(ev or {}).get('r_eventid'))
                closed += 1
            else:
                revert_closing(claim['id'])
                logger.error(f"#{tid}: GLPI close failed, left open for the next run")
                failed += 1

    verb = 'would close' if args.dry_run else 'closed'
    logger.info(f"Done: {verb} {closed}, mapping-only sync {synced}, failed {failed}")
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
