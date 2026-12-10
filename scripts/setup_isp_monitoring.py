#!/usr/bin/env python3
"""
ISP/WAN link monitoring -- the alerting half of the NOC "isp" requirements
(the customer-portal dashboard's "ISP / WAN Link Monitoring" card is the
display half; both read the same host macros below).

The WAN ports already get status / bits in+out / speed / errors / discards
items plus "Link down", "High error rate" and "High bandwidth usage" (95% of
*port* speed) triggers from "Network Generic Device by SNMP". What that
template can't do:

  - "No traffic": interface operationally UP but RX and TX both ~0 for 5
    continuous minutes (the ISP-side outage that never trips Link down).
  - High utilization against the *contracted ISP bandwidth* -- port speed is
    meaningless for that (1 Gbps port on a 100 Mbps plan; PortA1/A2 even
    report ifSpeed=4294967295, i.e. "unknown").
  - Internet reachability at all.

What it does:
  - Per WAN port (WAN_PORTS below) on the firewall host, creates host macros
    if missing (never overwrites a value someone already set in the UI):
      {$WAN.CAPACITY.MBPS:"<port>"}  contracted bandwidth, 0 = unknown
      {$WAN.NOTRAFFIC.BPS}           combined "no traffic" floor (1000 bps)
      {$WAN.UTIL.WARN}               utilization alert % (80)
    and two triggers:
      "<label> (<port>): No traffic for 5m"      -- Average
      "<label> (<port>): High utilization"       -- Warning, 5m sustained,
                                                        inert until capacity > 0
  - Creates host "ISP Internet Reachability" (group "ISP Monitoring") with
    ICMP simple checks to 8.8.8.8 and 1.1.1.1 from the Zabbix server, and a
    High trigger when BOTH are unreachable for 3 consecutive checks.

Set contracted bandwidth in Zabbix UI: Data collection > Hosts > <firewall>
> Macros -- no redeploy needed, the portal reads the same macro.

Idempotent: safe to re-run (skips anything that already exists).
Run: docker compose run --rm zabbix-automation python setup_isp_monitoring.py
"""

from zbx_client import get_client, logger

# (firewall host, physical port name, display label) -- keep in sync with
# customer-portal/api/services/zabbix.py WAN_LINKS_CONFIG.
WAN_PORTS = [
    ('Sysnet HO Sophos Firewall 1', 'PortA1', 'ISP Link 1'),
    ('Sysnet HO Sophos Firewall 1', 'PortA2', 'ISP Link 2'),
    ('Sysnet HO Sophos Firewall 2', 'Port1', 'ISP Link 1'),
]

DEFAULT_MACROS = {
    '{$WAN.NOTRAFFIC.BPS}': ('1000', 'ISP/WAN: combined in+out bps below which an UP WAN port counts as "no traffic"'),
    '{$WAN.UTIL.WARN}': ('80', 'ISP/WAN: utilization % (of contracted capacity) that raises High utilization'),
}

REACH_HOST = 'ISP Internet Reachability'
REACH_GROUP = 'ISP Monitoring'
REACH_TARGETS = ['8.8.8.8', '1.1.1.1']

SIMPLE_CHECK = 3
FLOAT, UINT = 0, 3
SEV_WARNING, SEV_AVERAGE, SEV_HIGH = 2, 3, 4


def port_items(client, hostid, port):
    items = client.call('item.get', {
        'hostids': hostid,
        'output': ['key_', 'name'],
        'search': {'name': f'Interface {port}('},
        'startSearch': True,
    })

    def find(fragment):
        return next((it['key_'] for it in items if fragment in it['name']), None)

    return find('Operational status'), find('Bits received'), find('Bits sent')


def ensure_macros(client, hostid, ports):
    existing = {m['macro'] for m in client.call('usermacro.get', {'hostids': hostid, 'output': ['macro']})}
    wanted = dict(DEFAULT_MACROS)
    for port, label in ports:
        wanted[f'{{$WAN.CAPACITY.MBPS:"{port}"}}'] = (
            '0', f'ISP/WAN: contracted bandwidth of {label} ({port}) in Mbps -- 0 = unknown, disables utilization alert')
    for macro, (value, desc) in wanted.items():
        if macro in existing:
            continue
        client.call('usermacro.create', {'hostid': hostid, 'macro': macro, 'value': value, 'description': desc})
        logger.info(f'  + macro {macro} = {value}')


def ensure_trigger(client, hostid, description, expression, priority, tags, comments):
    found = client.call('trigger.get', {'hostids': hostid, 'output': ['triggerid'], 'filter': {'description': description}})
    if found:
        logger.info(f'  = trigger exists: {description}')
        return
    client.call('trigger.create', {
        'description': description, 'expression': expression, 'priority': priority,
        'tags': tags, 'comments': comments, 'manual_close': 1,
    })
    logger.info(f'  + trigger: {description}')


def setup_wan_ports(client):
    by_host = {}
    for host, port, label in WAN_PORTS:
        by_host.setdefault(host, []).append((port, label))

    hosts = client.call('host.get', {'output': ['hostid', 'host'], 'filter': {'host': list(by_host)}})
    hostid_by_name = {h['host']: h['hostid'] for h in hosts}

    for host, ports in by_host.items():
        hostid = hostid_by_name.get(host)
        if not hostid:
            logger.warning(f'Host "{host}" not found in Zabbix -- skipping its WAN ports')
            continue
        logger.info(f'{host}:')
        ensure_macros(client, hostid, ports)

        for port, label in ports:
            status_key, in_key, out_key = port_items(client, hostid, port)
            if not (status_key and in_key and out_key):
                logger.warning(f'  {port}: status/in/out items not found (SNMP interface discovery?) -- skipping')
                continue
            h = f'/{host}/'
            cap = f'{{$WAN.CAPACITY.MBPS:"{port}"}}'
            tags = [{'tag': 'component', 'value': 'isp'}, {'tag': 'isp_port', 'value': port}]

            ensure_trigger(
                client, hostid,
                f'{label} ({port}): No traffic for 5m',
                f'last({h}{status_key})=1'
                f' and max({h}{in_key},5m)<{{$WAN.NOTRAFFIC.BPS}}'
                f' and max({h}{out_key},5m)<{{$WAN.NOTRAFFIC.BPS}}',
                SEV_AVERAGE, tags + [{'tag': 'scope', 'value': 'isp'}],
                'WAN interface is operationally UP (carrier present) but RX and TX have both stayed '
                'below {$WAN.NOTRAFFIC.BPS} for 5 minutes -- ISP-side outage, routing/NAT, or port shut upstream.',
            )
            ensure_trigger(
                client, hostid,
                f'{label} ({port}): High utilization (>{{$WAN.UTIL.WARN}}% of contracted bandwidth)',
                f'{cap}>0 and ('
                f'min({h}{in_key},5m)>{{$WAN.UTIL.WARN}}/100*{cap}*1000000'
                f' or min({h}{out_key},5m)>{{$WAN.UTIL.WARN}}/100*{cap}*1000000)',
                SEV_WARNING, tags + [{'tag': 'scope', 'value': 'performance'}],
                f'Download or upload has stayed above {{$WAN.UTIL.WARN}}% of {cap} Mbps for 5 minutes. '
                f'Inert while {cap} is 0 -- set it to the contracted ISP bandwidth on this host.',
            )


def setup_reachability(client):
    groups = client.call('hostgroup.get', {'output': ['groupid'], 'filter': {'name': [REACH_GROUP]}})
    groupid = groups[0]['groupid'] if groups else client.call('hostgroup.create', {'name': REACH_GROUP})['groupids'][0]

    hosts = client.call('host.get', {'output': ['hostid'], 'filter': {'host': [REACH_HOST]}})
    if hosts:
        hostid = hosts[0]['hostid']
        logger.info(f'{REACH_HOST}: exists')
    else:
        hostid = client.call('host.create', {
            'host': REACH_HOST, 'groups': [{'groupid': groupid}],
            'description': 'ICMP reachability of public resolvers from the Zabbix server -- '
                           'tells "internet down" apart from "one device down". Created by setup_isp_monitoring.py.',
            'tags': [{'tag': 'component', 'value': 'isp'}],
        })['hostids'][0]
        logger.info(f'+ host {REACH_HOST}')

    existing = {it['key_'] for it in client.call('item.get', {'hostids': hostid, 'output': ['key_']})}
    for target in REACH_TARGETS:
        for key, name, vtype, units in (
            (f'icmpping[{target},4]', f'Internet {target}: ICMP ping', UINT, ''),
            (f'icmppingloss[{target},4]', f'Internet {target}: ICMP loss', FLOAT, '%'),
            (f'icmppingsec[{target},4]', f'Internet {target}: ICMP response time', FLOAT, 's'),
        ):
            if key in existing:
                continue
            client.call('item.create', {
                'hostid': hostid, 'name': name, 'key_': key, 'type': SIMPLE_CHECK,
                'value_type': vtype, 'units': units, 'delay': '1m', 'history': '90d', 'trends': '365d',
                'tags': [{'tag': 'component', 'value': 'isp'}, {'tag': 'target', 'value': target}],
            })
            logger.info(f'  + item {key}')

    ensure_trigger(
        client, hostid,
        'Internet unreachable from HO (' + ' and '.join(REACH_TARGETS) + ' not responding)',
        ' and '.join(f'max(/{REACH_HOST}/icmpping[{t},4],#3)=0' for t in REACH_TARGETS),
        SEV_HIGH,
        [{'tag': 'component', 'value': 'isp'}, {'tag': 'scope', 'value': 'availability'}],
        'None of the public reachability targets answered ICMP for 3 consecutive checks from the '
        'Zabbix server -- HO internet is down (check the ISP / WAN link triggers on the firewalls).',
    )


def main():
    client = get_client()
    setup_wan_ports(client)
    setup_reachability(client)


if __name__ == '__main__':
    main()
