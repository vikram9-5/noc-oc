#!/usr/bin/env python3
"""
Parent -> child (topology) trigger dependencies, so one upstream outage
raises ONE problem instead of one per device behind it.

This replaces what the global event-correlation rules were meant to do
(see event_correlation.py for why those are disabled): a dependency
SUPPRESSES the child problem while the parent is in problem -- it never
closes a still-true problem, so nothing re-fires in a loop.

How Zabbix reaches things (checked with traceroute 2026-09-28): the server
runs in Oracle Cloud; every HO subnet (172.16.x) comes over ONE site-to-site
VPN (~40 ms), and branch NVRs / public websites over the Internet.

    ISP Internet Reachability  (Zabbix's own Internet)
     ├── branch NVRs (public IPs), public websites
     └── HO Site Link (VPN)   <- created here: pings FW1, CORE SWITCH and
          │                      SRV-CORE-SWITCH; problem only when ALL
          │                      three are silent for 3 checks
          ├── Sophos FW1, Sophos FW2, other 172.16.x hosts (15.x, 22.x)
          ├── CORE SWITCH (172.16.21.2)     -> every other 172.16.21.x host
          └── SRV-CORE-SWITCH (172.16.16.2) -> every other 172.16.16.x host

Only each child's AVAILABILITY triggers (ICMP unavailable / loss / latency,
SNMP no data, agent not available, hypervisor down, ISAPI not reachable)
get the parent dependency; everything else on the host already depends on
its own availability trigger via the templates.

Also fixes two availability signals that were flapping on their own:
  - "VMware Hypervisor: Hypervisor is down" fired on ONE lost ping
    (last(icmpping[])=0); ~40% of pings to ESXi are lost over the VPN, so
    it flapped ~100x/day. Now needs 3 consecutive failures, like every
    other ICMP trigger.
  - Sophos FW2 (172.16.16.1) drops ~50% of pings (ICMP limited on that
    interface) while SNMP is 100% up -- its ICMP triggers are disabled on
    that host and "No SNMP data collection" is its availability signal.

Idempotent: re-computes every managed dependency from scratch and keeps any
dependency that isn't one of the managed parent triggers.

Run: docker compose run --rm zabbix-automation python setup_topology_dependencies.py [--dry-run]
"""

import ipaddress
import re
import sys

from zbx_client import get_client, logger

DRY_RUN = '--dry-run' in sys.argv

LINK_HOST = 'HO-Site-Link-VPN'  # technical name (no brackets allowed)
LINK_NAME = 'HO Site Link (VPN)'
LINK_GROUP = 'ISP Monitoring'
LINK_PROBES = [('172.16.21.1', 'Sophos FW1'), ('172.16.21.2', 'CORE SWITCH'), ('172.16.16.2', 'SRV-CORE-SWITCH')]
LINK_TRIGGER = 'HO site unreachable over VPN (FW1, CORE SWITCH and SRV-CORE-SWITCH all not answering)'

ISP_HOST = 'ISP Internet Reachability'
HO_NET = ipaddress.ip_network('172.16.0.0/16')
SUBNET_PARENTS = {  # subnet -> (parent host, parent trigger name pattern)
    ipaddress.ip_network('172.16.21.0/24'): 'CORE SWITCH',
    ipaddress.ip_network('172.16.16.0/24'): 'SRV-CORE-SWITCH',
}
FIREWALLS = {'Sysnet HO Sophos Firewall 1', 'Sysnet HO Sophos Firewall 2'}
ICMP_DISABLED_HOSTS = {'Sysnet HO Sophos Firewall 2'}

CHILD_AVAIL_RE = re.compile(
    r'Unavailable by ICMP ping|High ICMP ping (loss|response time)|No SNMP data collection|'
    r'Zabbix agent is not available|Hypervisor is down|Not reachable over ISAPI|'
    r'Website .*(down|unreachable)', re.I)
PARENT_RE = re.compile(r'Unavailable by ICMP ping', re.I)


def act(msg):
    logger.info(f"{'[DRY-RUN] ' if DRY_RUN else ''}{msg}")


def ensure_link_host(client):
    """Synthetic host that answers 'is the VPN to HO up?'. Returns its trigger id."""
    hosts = client.call('host.get', {'output': ['hostid'], 'filter': {'host': LINK_HOST}})
    if hosts:
        hostid = hosts[0]['hostid']
    else:
        group = client.call('hostgroup.get', {'output': ['groupid'], 'filter': {'name': LINK_GROUP}})
        act(f"CREATE host '{LINK_HOST}'")
        if DRY_RUN:
            return None
        if not group:
            group = [{'groupid': client.call('hostgroup.create', {'name': LINK_GROUP})['groupids'][0]}]
        hostid = client.call('host.create', {
            'host': LINK_HOST, 'name': LINK_NAME, 'groups': [{'groupid': group[0]['groupid']}],
            'description': 'Synthetic: pings the HO edge over the site-to-site VPN. Parent of every '
                           'HO (172.16.x) device. Managed by scripts/setup_topology_dependencies.py.',
            'tags': [{'tag': 'scope', 'value': 'availability'}, {'tag': 'site', 'value': 'HO'}],
        })['hostids'][0]

    have = {i['key_'] for i in client.call('item.get', {'output': ['key_'], 'hostids': hostid})}
    for ip, label in LINK_PROBES:
        key = f'icmpping[{ip},3]'
        if key not in have:
            act(f"CREATE item {LINK_HOST}: {key}")
            if not DRY_RUN:
                client.call('item.create', {
                    'hostid': hostid, 'name': f'HO probe {label} ({ip}): ICMP ping', 'key_': key,
                    'type': 3, 'value_type': 3, 'delay': '1m', 'history': '31d',
                    'tags': [{'tag': 'component', 'value': 'vpn'}]})

    expr = ' and '.join(f'max(/{LINK_HOST}/icmpping[{ip},3],#3)=0' for ip, _ in LINK_PROBES)
    trig = client.call('trigger.get', {'output': ['triggerid'], 'hostids': hostid,
                                       'filter': {'description': LINK_TRIGGER}})
    if trig:
        return trig[0]['triggerid']
    act(f"CREATE trigger {LINK_TRIGGER}")
    if DRY_RUN:
        return None
    return client.call('trigger.create', {
        'description': LINK_TRIGGER, 'expression': expr, 'priority': 5,
        'comments': 'All three HO edge devices stopped answering pings from Zabbix (Oracle Cloud) '
                    'for 3 checks: the site-to-site VPN or HO Internet is down. Every HO device '
                    'depends on this, so they stay quiet while it is open.',
        'tags': [{'tag': 'scope', 'value': 'availability'}, {'tag': 'component', 'value': 'vpn'}],
    })['triggerids'][0]


def fix_signals(client, hosts_by_name):
    # ESXi: one lost ping must not mean "hypervisor down".
    tpl = client.call('template.get', {'output': ['templateid'], 'filter': {'host': 'VMware Hypervisor'}})
    if tpl:
        for t in client.call('trigger.get', {'output': ['triggerid', 'expression'], 'templateids': tpl[0]['templateid'],
                                             'filter': {'description': 'Hypervisor is down'}, 'inherited': False}) or []:
            want = 'max(/VMware Hypervisor/icmpping[],#3)=0'
            if t['expression'].replace(' ', '') != want:
                act(f"UPDATE template VMware Hypervisor 'Hypervisor is down': {t['expression']} -> {want}")
                if not DRY_RUN:
                    client.call('trigger.update', {'triggerid': t['triggerid'], 'expression': want})

    # FW2: ICMP is filtered on that interface; SNMP is the reliable signal.
    for name in ICMP_DISABLED_HOSTS:
        h = hosts_by_name.get(name)
        if not h:
            continue
        for t in client.call('trigger.get', {'output': ['triggerid', 'description', 'status'], 'hostids': h['hostid'],
                                             'search': {'description': 'ICMP'}}) or []:
            if t['status'] == '0':
                act(f"DISABLE on {name}: {t['description']}")
                if not DRY_RUN:
                    client.call('trigger.update', {'triggerid': t['triggerid'], 'status': 1})


def main():
    client = get_client()
    raw = client.call('host.get', {'output': ['hostid', 'name'], 'filter': {'status': 0},
                                   'selectInterfaces': ['ip', 'main'], 'selectHostGroups': ['name']}) or []
    hosts = {}
    for h in raw:
        iface = next((i for i in h['interfaces'] if i['main'] == '1'), (h['interfaces'] or [{'ip': ''}])[0])
        try:
            ip = ipaddress.ip_address(iface.get('ip', ''))
        except ValueError:
            ip = None
        hosts[h['name']] = {'hostid': h['hostid'], 'ip': ip, 'groups': [g['name'] for g in h['hostgroups']]}

    fix_signals(client, hosts)
    # The VPN link host pings this site's HO edge devices. On a deployment
    # that doesn't monitor any of them (a new customer / test server) it
    # would only raise a false "HO site unreachable" Disaster -- and a GLPI
    # ticket -- every few minutes, so only build it where they exist.
    probe_ips = {ip for ip, _ in LINK_PROBES}
    if any(h['ip'] is not None and str(h['ip']) in probe_ips for h in hosts.values()):
        link_tid = ensure_link_host(client)
    else:
        logger.info(f"None of the HO edge devices ({', '.join(sorted(probe_ips))}) is monitored here -- "
                    f"skipping '{LINK_NAME}'")
        link_tid = None

    def first_trigger(hostname, pattern):
        h = hosts.get(hostname)
        if not h:
            return None
        for t in client.call('trigger.get', {'output': ['triggerid', 'description'], 'hostids': h['hostid'],
                                             'filter': {'status': 0}}) or []:
            if pattern.search(t['description']):
                return t['triggerid']
        return None

    isp_tid = first_trigger(ISP_HOST, re.compile('Internet unreachable', re.I))
    subnet_tid = {net: first_trigger(name, PARENT_RE) for net, name in SUBNET_PARENTS.items()}
    managed_parents = {tid for tid in [isp_tid, link_tid, *subnet_tid.values()] if tid}

    # child host -> parent trigger id
    plan = {}
    for name, h in hosts.items():
        if name in (ISP_HOST, LINK_NAME):
            continue
        ip = h['ip']
        parent = None
        if ip and ip in HO_NET:
            parent = link_tid
            if name not in FIREWALLS and name not in SUBNET_PARENTS.values():
                for net, tid in subnet_tid.items():
                    if ip in net and tid:
                        parent = tid
        elif (ip and ip.is_global) or 'Website' in h['groups']:
            parent = isp_tid
        if parent:
            plan[name] = parent
    if link_tid and isp_tid:
        plan[LINK_NAME] = isp_tid
        hosts.setdefault(LINK_NAME, {'hostid': client.call('host.get', {'output': ['hostid'], 'filter': {'host': LINK_HOST}})[0]['hostid']})

    changed = linked = 0
    for name, parent in sorted(plan.items()):
        triggers = client.call('trigger.get', {'output': ['triggerid', 'description'], 'hostids': hosts[name]['hostid'],
                                               'selectDependencies': ['triggerid']}) or []
        for t in triggers:
            is_link = name == LINK_NAME and t['triggerid'] == link_tid
            if t['triggerid'] == parent or (t['triggerid'] == link_tid and not is_link) \
                    or not (is_link or CHILD_AVAIL_RE.search(t['description'])):
                continue
            current = [d['triggerid'] for d in t['dependencies']]
            want = [d for d in current if d not in managed_parents] + [parent]
            linked += 1
            if sorted(want) == sorted(current):
                continue
            changed += 1
            act(f"{name} :: {t['description'][:60]}  -> depends on parent {parent}")
            if not DRY_RUN:
                client.call('trigger.update', {'triggerid': t['triggerid'],
                                               'dependencies': [{'triggerid': d} for d in want]})

    logger.info(f"Topology dependencies: {len(plan)} child hosts, {linked} availability triggers linked "
                f"to a parent ({changed} changed){' [DRY-RUN]' if DRY_RUN else ''}.")


if __name__ == '__main__':
    main()
