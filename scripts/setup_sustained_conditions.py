#!/usr/bin/env python3
"""
NOC "Alert Improvement" spec, items 5-6: CPU/Disk/Temperature triggers
should only fire on a SUSTAINED breach (5 minutes), not a single instant
reading -- and their Warning/Critical thresholds need to be visible for
review instead of buried one-by-one in the Zabbix UI.

What it does:
  1. Finds every enabled trigger whose expression touches an item key that
     looks like CPU, disk/filesystem, or temperature (see KEY_PATTERNS).
  2. For each one, inspects the aggregate function already used:
       - already has a time window (avg/min/max(...,<period>)) -> left
         alone, just listed in the threshold-review report below.
       - a bare instant read (e.g. last(/host/key)>90, or an aggregate
         with NO period) -> REWRITTEN to min(/host/key,5m)>90 -- min (not
         avg) because "sustained" means every sample in the window must
         have breached the threshold, not just the average of them.
       - anything else (multi-function expressions, unusual syntax) ->
         left alone and flagged "needs manual review" -- this script never
         guesses at rewriting an expression it can't fully parse.
     Only the simple func(/host/key[,period])CMPvalue shape is rewritten;
     that covers the stock Zabbix agent templates (Linux/Windows CPU,
     filesystem, temperature sensor triggers), which is what this is for.
  3. Prints a threshold-review table (host, trigger, severity, function,
     window, comparison, threshold value) grouped by category, so the NOC
     can eyeball current Warning/Critical thresholds in one place instead
     of digging through Data collection > Hosts > Triggers per host.

Idempotent: re-running finds nothing left to rewrite once triggers already
use a >=5m window, and only re-prints the review table.

SUSTAINED_WINDOW is configurable via .env (default 5m, matching the spec).
"""

import os
import re
from collections import defaultdict
from zbx_client import get_client, logger

SUSTAINED_WINDOW = os.environ.get('SUSTAINED_WINDOW', '5m').strip()

SEVERITY_NAMES = {
    '0': 'Not classified', '1': 'Information', '2': 'Warning',
    '3': 'Average', '4': 'High', '5': 'Disaster',
}

KEY_PATTERNS = {
    'cpu': re.compile(r'system\.cpu\.(util|load)', re.IGNORECASE),
    'disk': re.compile(r'vfs\.fs\.(pused|size|used)', re.IGNORECASE),
    'temperature': re.compile(r'sensor|temp', re.IGNORECASE),
}

# func(/host/key[,period])CMPvalue -- the only shape this script will touch.
# period is optional; when absent the function reads the single latest value.
SIMPLE_EXPR_RE = re.compile(
    r'^(?P<func>last|avg|min|max)\(/(?P<host>[^/]+)/(?P<key>[^,)]+)(?:,(?P<period>[^)]+))?\)'
    r'(?P<cmp>[<>=!]+)(?P<value>.+)$'
)

# A period like "5m", "300s", "1h" already has a time window on it --
# anything with a unit suffix or that isn't a bare "0"/blank counts. A user
# macro ({$THR.SUSTAIN} from setup_thresholds.py) is a window too -- without
# this, those 30m triggers would get "rewritten" down to SUSTAINED_WINDOW.
HAS_TIME_WINDOW_RE = re.compile(r'^(\d+[smhdw]|\{\$[^}]+\})$', re.IGNORECASE)


def categorize(key):
    for category, pattern in KEY_PATTERNS.items():
        if pattern.search(key):
            return category
    return None


def main():
    client = get_client()

    triggers = client.call('trigger.get', {
        'output': ['triggerid', 'description', 'expression', 'priority', 'status'],
        'selectHosts': ['name'],
        'selectItems': ['key_'],
        'filter': {'status': 0},  # enabled only
        'monitored': True,
    }) or []

    review = defaultdict(list)
    rewritten, needs_review, already_sustained = 0, 0, 0

    for trig in triggers:
        item_keys = [i['key_'] for i in trig.get('items', [])]
        category = None
        for key in item_keys:
            category = categorize(key)
            if category:
                break
        if not category:
            continue

        host_name = trig['hosts'][0]['name'] if trig.get('hosts') else '?'
        expr = trig['expression']
        m = SIMPLE_EXPR_RE.match(expr.strip())

        if not m:
            needs_review += 1
            review[category].append({
                'host': host_name, 'trigger': trig['description'],
                'severity': SEVERITY_NAMES.get(trig['priority'], trig['priority']),
                'window': 'n/a', 'cmp': '?', 'value': '?',
                'note': 'NEEDS MANUAL REVIEW (multi-function/unusual expression)',
            })
            continue

        period = m.group('period')
        has_window = bool(period and HAS_TIME_WINDOW_RE.match(period.strip()))

        if has_window:
            already_sustained += 1
            review[category].append({
                'host': host_name, 'trigger': trig['description'],
                'severity': SEVERITY_NAMES.get(trig['priority'], trig['priority']),
                'window': period, 'cmp': m.group('cmp'), 'value': m.group('value'),
                'note': 'OK (already sustained)',
            })
            continue

        new_expr = f"min(/{m.group('host')}/{m.group('key')},{SUSTAINED_WINDOW}){m.group('cmp')}{m.group('value')}"
        try:
            client.call('trigger.update', {'triggerid': trig['triggerid'], 'expression': new_expr})
            rewritten += 1
            logger.info(f"'{trig['description']}' on '{host_name}': {expr} -> {new_expr}")
            review[category].append({
                'host': host_name, 'trigger': trig['description'],
                'severity': SEVERITY_NAMES.get(trig['priority'], trig['priority']),
                'window': SUSTAINED_WINDOW, 'cmp': m.group('cmp'), 'value': m.group('value'),
                'note': f'REWRITTEN (was instant, now sustained {SUSTAINED_WINDOW})',
            })
        except Exception as e:
            needs_review += 1
            logger.warning(f"Could not rewrite '{trig['description']}' on '{host_name}': {e}")
            review[category].append({
                'host': host_name, 'trigger': trig['description'],
                'severity': SEVERITY_NAMES.get(trig['priority'], trig['priority']),
                'window': 'n/a', 'cmp': m.group('cmp'), 'value': m.group('value'),
                'note': f'NEEDS MANUAL REVIEW (rewrite failed: {e})',
            })

    logger.info("=" * 100)
    logger.info("THRESHOLD REVIEW -- CPU / Disk / Temperature triggers (for NOC sign-off)")
    logger.info("=" * 100)
    for category, rows in review.items():
        logger.info(f"-- {category.upper()} --")
        for r in rows:
            logger.info(f"  [{r['severity']:>13}] {r['host']} :: {r['trigger']} "
                         f"-- window={r['window']} threshold: {r['cmp']}{r['value']} -- {r['note']}")
    logger.info("=" * 100)
    logger.info(f"Sustained-condition setup complete: {rewritten} trigger(s) rewritten to "
                f"{SUSTAINED_WINDOW} sustained, {already_sustained} already sustained, "
                f"{needs_review} flagged for manual review.")


if __name__ == '__main__':
    main()
