#!/usr/bin/env python3
"""
Trigger dependencies: stop a single unreachable host from firing a wall of
derivative alerts (CPU unknown, disk unknown, service down, no data...) on
top of the one real "host unreachable" problem.

Deliberately SAME-HOST ONLY: every non-availability trigger on a host is
made to depend on that SAME host's own availability trigger (the one
zabbix_tagger.py tagged scope=availability). This is never cross-host --
a dependency is never created between different hosts' triggers -- so a
switch/firewall going down cannot suppress an unrelated server's real
problems. (Suppressing symptoms of one specific outage across multiple
hosts is what scripts/event_correlation.py already handles, via the
"host down closes other problems for that host" correlation rule -- that
one operates cross-host safely because it uses the "host" tag to match,
not a blind dependency graph.)

Idempotent: only adds a dependency if it doesn't already exist; never
removes a dependency someone configured manually.

Requires zabbix_tagger.py to have run at least once (adds the
scope=availability tag this script looks for).
"""

from zbx_client import get_client, logger

MASTER_PREFERENCE = (
    'unavailable by icmp ping',
    'zabbix agent is not available',
    'no snmp data collection',
)


def _master_rank(trigger):
    name = trigger['description'].lower()
    for rank, needle in enumerate(MASTER_PREFERENCE):
        if needle in name:
            return (rank, int(trigger['triggerid']))
    return (len(MASTER_PREFERENCE), int(trigger['triggerid']))


def main():
    client = get_client()

    hosts = client.call('host.get', {
        'output': ['hostid', 'name'],
        'filter': {'status': 0},  # enabled hosts only
    }) or []

    total_deps_added = 0
    hosts_with_no_availability_trigger = 0

    for host in hosts:
        triggers = client.call('trigger.get', {
            'output': ['triggerid', 'description', 'status'],
            'hostids': host['hostid'],
            'selectTags': ['tag', 'value'],
            'selectDependencies': ['triggerid'],
        }) or []

        availability_triggers = [
            t for t in triggers
            if any(tag.get('tag') == 'scope' and tag.get('value') == 'availability' for tag in t.get('tags', []))
        ]
        if not availability_triggers:
            hosts_with_no_availability_trigger += 1
            continue

        # Pick the master deterministically: plain reachability first (ICMP,
        # then agent, then SNMP). trigger.get order is not stable, and "first
        # found" once made 'Dell R740: Memory amount has changed' the master
        # on a host and left every NVR ISAPI trigger without an ICMP
        # dependency (audit 2026-10-16).
        master = min(availability_triggers, key=_master_rank)

        for t in triggers:
            if t['triggerid'] == master['triggerid']:
                continue  # never depend on itself
            if t['status'] != '0':
                continue  # skip disabled triggers

            existing_dep_ids = {d['triggerid'] for d in t.get('dependencies', [])}
            if master['triggerid'] in existing_dep_ids:
                continue  # already set up

            new_deps = list(t.get('dependencies', [])) + [{'triggerid': master['triggerid']}]
            try:
                client.call('trigger.update', {'triggerid': t['triggerid'], 'dependencies': new_deps})
                total_deps_added += 1
            except Exception as e:
                logger.warning(f"Could not add dependency for trigger '{t['description']}' "
                                f"on host '{host['name']}': {e}")
                continue

        logger.info(f"Host '{host['name']}': {len(triggers) - 1} trigger(s) now depend on "
                     f"'{master['description']}'")

    logger.info(f"Trigger dependency setup complete: {total_deps_added} new dependency link(s) added "
                f"across {len(hosts)} host(s) ({hosts_with_no_availability_trigger} host(s) had no "
                f"availability trigger to depend on, skipped).")


if __name__ == '__main__':
    main()
