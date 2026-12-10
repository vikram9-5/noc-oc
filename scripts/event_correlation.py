#!/usr/bin/env python3
"""
Sets up Zabbix native Event Correlation so duplicate/stale problems get
auto-closed instead of piling up.

Rules created (idempotent -- each is looked up by name and updated in place
if it already exists, so this is safe to re-run):

  1. "Auto-close: host-down suppresses other problems"
     Original rule, unchanged. If a NEW problem fires with tag
     scope=availability (host unreachable / agent down style trigger) on a
     host, every OTHER open problem on that SAME host (matched via the
     "host" tag) is closed -- if the host is down, the rest is just noise
     from the same outage.

  2-8. The 7 granular rules from the NOC's "Event Correlation Rules" spec:
     interface, network, snmp, performance, service, storage, vpn. Each
     closes the OLDER of two problems that share the same corr_scope tag
     (which rule they belong to) AND the same corr_key tag (what makes them
     "the same interface / site / metric / service / filesystem / tunnel").
     Both tags are set by scripts/zabbix_tagger.py -- see its
     tag_correlation_scopes() and tag_lld_correlation_prototypes() for
     exactly how corr_key is built per category:
       - interface  -> host + interface name (from the {#IFNAME} LLD macro)
       - storage    -> host + filesystem (from the {#FSNAME} LLD macro)
       - performance -> host + metric bucket (cpu/memory/disk_io/latency/bandwidth)
       - service    -> host + app/service name (Apache, MySQL, ...)
       - network    -> site ("Location/<name>" hostgroup) -- a site-wide
                        outage should collapse to one open alert, not one
                        per host at that site
       - snmp       -> site + device class -- same reasoning, narrowed to
                        one device class so e.g. switches and firewalls at
                        the same site don't get merged together
     "vpn" is not a separate tag: Zabbix discovers VPN tunnel interfaces
     (tun*/ipsec*/ppp*/wg*/gre*/vxlan*) through the exact same LLD mechanism
     as physical ports, so it shares corr_scope=interface and is instead
     picked out with a "contains" condition on corr_key (see vpn_rule()).

DISABLED BY DEFAULT (2026-09-28): every rule here uses "close old events",
and Zabbix closing a problem whose trigger condition is STILL TRUE resets
the trigger to OK -- so on the very next sample it fires again, gets closed
again, and so on every minute. Measured over 7 days: 87% of all problem
closes were these forced closes, and they caused 95% of all alert emails
(~22,000/day, e.g. DB01 memory steady at 94% re-alerting every minute).
Rule 1 made it worse: stock Zabbix templates put scope=availability on
things like "FS: Space is critically low" (meaning "affects availability"),
which this rule treats as "host is down".
The same de-duplication now comes from trigger dependencies, which suppress
without closing: setup_trigger_dependencies.py (same-host availability) and
setup_thresholds.py (Warning -> Critical -> Disaster). The rules are still
created/updated here so they're visible in Data collection > Event
correlation, just with status Disabled. Set CORRELATION_ENABLED=true in
.env only if every rule has been reworked to avoid the loop above.

Requires scripts/zabbix_tagger.py to have run at least once (adds the
scope/corr_scope/corr_key tags these rules match on). deploy.sh runs them
in the right order (zabbix_tagger.py before event_correlation.py).
"""

import os

from zbx_client import get_client, logger

ENABLED = os.environ.get('CORRELATION_ENABLED', 'false').strip().lower() in ('1', 'true', 'yes')

# Event tag pair: old event's corr_key must equal new event's corr_key.
TAG_PAIR = {'type': '3', 'oldtag': 'corr_key', 'newtag': 'corr_key', 'operator': '0'}
CLOSE_OLD_EVENTS = [{'type': '0'}]

VPN_IFACE_TOKENS = ["tun", "ipsec", "ppp", "wg", "gre", "vxlan"]


def scope_rule(name: str, scope_value: str, description: str) -> dict:
    """Standard shape shared by 6 of the 7 new rules: same corr_scope +
    same corr_key on both the old and new event -> close the old one."""
    return {
        'name': name,
        'description': description,
        'conditions': [
            {'type': '5', 'tag': 'corr_scope', 'operator': '0', 'value': scope_value},  # new event
            {'type': '4', 'tag': 'corr_scope', 'operator': '0', 'value': scope_value},  # old event
            dict(TAG_PAIR),
        ],
        'evaltype': '1',  # And
        'operations': CLOSE_OLD_EVENTS,
    }


def vpn_rule() -> dict:
    """Same matching as scope_rule(..., 'interface', ...) but restricted to
    corr_key values that look like a VPN/tunnel interface -- see module
    docstring for why this can't just be its own tag."""
    conditions = [
        {'type': '5', 'tag': 'corr_scope', 'operator': '0', 'value': 'interface'},  # A - new event
        {'type': '4', 'tag': 'corr_scope', 'operator': '0', 'value': 'interface'},  # B - old event
        dict(TAG_PAIR),                                                             # C - tag pair
    ]
    or_letters = []
    for i, token in enumerate(VPN_IFACE_TOKENS):
        letter = chr(ord('D') + i)
        conditions.append({'type': '5', 'tag': 'corr_key', 'operator': '2', 'value': token})  # "contains"
        or_letters.append(letter)

    for cond, letter in zip(conditions, ['A', 'B', 'C'] + or_letters):
        cond['formulaid'] = letter

    formula = 'A and B and C and (' + ' or '.join(or_letters) + ')'

    return {
        'name': 'Auto-close: duplicate VPN tunnel down alerts',
        'description': (
            'Subset of the "interface" correlation rule restricted to tunnel-style '
            'interfaces (tun*/ipsec*/ppp*/wg*/gre*/vxlan*) via a "contains" condition '
            'on corr_key. Auto-generated by scripts/event_correlation.py.'
        ),
        'conditions': conditions,
        'evaltype': '3',  # Custom expression
        'formula': formula,
        'operations': CLOSE_OLD_EVENTS,
    }


RULES = [
    {
        'name': "Auto-close: host-down suppresses other problems",
        'description': (
            'Auto-generated by scripts/event_correlation.py. '
            'When a host-down/unreachable problem occurs, closes other open '
            'problems on the same host (matched via the "host" tag added by '
            'zabbix_tagger.py) since they are likely just symptoms of the outage.'
        ),
        'conditions': [
            {'type': '5', 'tag': 'scope', 'operator': '0', 'value': 'availability'},
            {'type': '3', 'oldtag': 'host', 'newtag': 'host', 'operator': '0'},
        ],
        'evaltype': '1',
        'operations': CLOSE_OLD_EVENTS,
    },
    scope_rule(
        'Auto-close: duplicate Interface problems (same interface)',
        'interface',
        'Duplicate problems for the same physical interface (Link down, High '
        'bandwidth usage, High error rate, etc -- matched on host+interface via '
        'the corr_key tag zabbix_tagger.py sets from the {#IFNAME} LLD macro) '
        'close the older one. Auto-generated by scripts/event_correlation.py.',
    ),
    scope_rule(
        'Auto-close: duplicate Network/connectivity problems (same site)',
        'network',
        'Duplicate ICMP/connectivity-down problems across hosts in the same site '
        '("Location/<name>" hostgroup, via corr_key=site) close the older one -- '
        'a site-wide outage should not leave one open alert per host. '
        'Auto-generated by scripts/event_correlation.py.',
    ),
    scope_rule(
        'Auto-close: duplicate SNMP collection-failure problems (same site/class)',
        'snmp',
        '"No SNMP data collection" problems for the same site + device class '
        '(corr_key = site:class) close the older one. '
        'Auto-generated by scripts/event_correlation.py.',
    ),
    scope_rule(
        'Auto-close: duplicate Performance problems (same metric)',
        'performance',
        'Duplicate performance problems for the same host + metric bucket '
        '(cpu/memory/disk_io/latency/bandwidth, via corr_key) close the older '
        'one. Auto-generated by scripts/event_correlation.py.',
    ),
    scope_rule(
        'Auto-close: duplicate Service availability problems (same service)',
        'service',
        'Duplicate "Service is down/restarted/unavailable" problems for the '
        'same host + named service (Apache, MySQL, etc, via corr_key) close '
        'the older one. Auto-generated by scripts/event_correlation.py.',
    ),
    scope_rule(
        'Auto-close: duplicate Storage/filesystem capacity problems (same filesystem)',
        'storage',
        'Duplicate filesystem capacity/read-only problems for the same host + '
        'filesystem (via corr_key, from the {#FSNAME} LLD macro) close the '
        'older one. Auto-generated by scripts/event_correlation.py.',
    ),
    vpn_rule(),
]


def main():
    client = get_client()

    created, updated = 0, 0
    for rule in RULES:
        name = rule['name']
        existing = client.call('correlation.get', {
            'output': ['correlationid', 'name'],
            'filter': {'name': [name]},
        }) or []

        payload = {
            'name': name,
            'description': rule['description'],
            'status': '0' if ENABLED else '1',  # 0 = enabled, 1 = disabled
            'filter': {
                'evaltype': rule['evaltype'],
                'conditions': rule['conditions'],
            },
            'operations': rule['operations'],
        }
        if 'formula' in rule:
            payload['filter']['formula'] = rule['formula']

        if existing:
            correlation_id = existing[0]['correlationid']
            payload['correlationid'] = correlation_id
            client.call('correlation.update', payload)
            logger.info(f"Updated correlation rule '{name}' (id={correlation_id})")
            updated += 1
        else:
            result = client.call('correlation.create', payload)
            logger.info(f"Created correlation rule '{name}' (id={result['correlationids'][0]})")
            created += 1

    logger.info(f"Event correlation setup complete: {created} created, {updated} updated "
                f"({len(RULES)} rule(s) total, {'ENABLED' if ENABLED else 'all DISABLED'}).")


if __name__ == '__main__':
    main()
