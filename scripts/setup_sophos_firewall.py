#!/usr/bin/env python3
"""
Sophos XGS/SFOS firewall monitoring -- the data the generic SNMP template
never collects.

The firewalls were only linked to "Network Generic Device by SNMP", which
gives ping + interface counters + uptime and nothing else, so the Grafana
"Firewall Monitoring" dashboard had no CPU/memory/disk/VPN/licence data to
show at all. Every value below was confirmed with snmpwalk against both HO
firewalls (SFOS 21.0.2, XGS2100) before being added here.

What it does:
  - Creates template "Sophos XGS by SNMP (custom)" (if missing) with:
      CPU utilization  -- HOST-RESOURCES hrProcessorLoad, averaged over cores
      Memory / Swap / Disk utilization %, live users  -- SFOS-FIREWALL-MIB
      Firmware version (text)
      Licence status per subscription (value-mapped)
      IPsec VPN discovery -> per-tunnel connection status / activated
  - Links it to every host whose sysObjectID is Sophos SFOS
    (.1.3.6.1.4.1.2604.5), alongside the existing generic template.

Deliberately creates NO triggers -- this only adds data. (Warning-severity
triggers here would page through setup_alerting.py's Warning tier, and two
HO tunnels are already down, so that's a separate, explicit decision.)

Idempotent: safe to re-run (skips anything that already exists).
Run: docker compose run --rm zabbix-automation python setup_sophos_firewall.py
"""

from zbx_client import get_client, logger

TEMPLATE_HOST = 'Sophos XGS by SNMP custom'
TEMPLATE_NAME = 'Sophos XGS by SNMP (custom)'
TEMPLATE_GROUP = 'Templates/Network devices'
SOPHOS_SYSOBJECTID = '.1.3.6.1.4.1.2604.5'

SFOS = '1.3.6.1.4.1.2604.5.1'
VPN_TABLE = f'{SFOS}.6.1.1.1.1'

SNMP_AGENT = 20
DEPENDENT = 18
FLOAT, CHAR, UINT = 0, 1, 3
PREPROC_JS = 21

CPU_AVG_JS = r"""
var loads = value.split('\n').map(function (line) {
    var m = line.match(/:\s*(\d+)\s*$/);
    return m ? parseInt(m[1], 10) : null;
}).filter(function (v) { return v !== null; });
if (!loads.length) throw 'no hrProcessorLoad values';
return loads.reduce(function (a, b) { return a + b; }, 0) / loads.length;
"""

VALUEMAPS = {
    'Sophos licence status': [
        ('0', 'None'), ('1', 'Evaluating'), ('2', 'Not subscribed'),
        ('3', 'Subscribed'), ('4', 'Expired'), ('5', 'Deactivated'),
    ],
    'Sophos VPN connection status': [
        ('0', 'Inactive'), ('1', 'Active'), ('2', 'Partially active'),
    ],
    'Sophos VPN activated': [('0', 'Inactive'), ('1', 'Active')],
}

LICENCES = [
    (1, 'base', 'Base Firewall'),
    (2, 'network', 'Network Protection'),
    (3, 'web', 'Web Protection'),
    (4, 'email', 'Email Protection'),
    (5, 'webserver', 'Web Server Protection'),
    (6, 'sandstorm', 'Sandstorm'),
    (7, 'support', 'Enhanced Support'),
    (8, 'support_plus', 'Enhanced Plus Support'),
    (9, 'orchestration', 'Central Orchestration'),
]


def tags(component):
    return [{'tag': 'component', 'value': component}]


def ensure_template(client):
    existing = client.call('template.get', {
        'output': ['templateid'], 'filter': {'host': [TEMPLATE_HOST]},
    })
    if existing:
        logger.info(f"Template '{TEMPLATE_HOST}' already exists")
        return existing[0]['templateid'], False

    groups = client.call('templategroup.get', {
        'output': ['groupid'], 'filter': {'name': [TEMPLATE_GROUP]},
    })
    if groups:
        groupid = groups[0]['groupid']
    else:
        groupid = client.call('templategroup.create', {'name': TEMPLATE_GROUP})['groupids'][0]

    templateid = client.call('template.create', {
        'host': TEMPLATE_HOST,
        'name': TEMPLATE_NAME,
        'groups': [{'groupid': groupid}],
        'description': 'Sophos SFOS-FIREWALL-MIB + HOST-RESOURCES CPU. '
                       'Created by scripts/setup_sophos_firewall.py.',
        'macros': [{'macro': '{$SNMP_COMMUNITY}', 'value': 'public'}],
    })['templateids'][0]
    logger.info(f"Created template '{TEMPLATE_HOST}' ({templateid})")
    return templateid, True


def populate_template(client, templateid):
    vm_ids = {}
    for name, mappings in VALUEMAPS.items():
        vm_ids[name] = client.call('valuemap.create', {
            'hostid': templateid, 'name': name,
            'mappings': [{'value': v, 'newvalue': n} for v, n in mappings],
        })['valuemapids'][0]

    def snmp_item(name, key, oid, value_type, delay, units='', component='system', **extra):
        params = {
            'hostid': templateid, 'name': name, 'key_': key, 'type': SNMP_AGENT,
            'snmp_oid': oid, 'value_type': value_type, 'delay': delay,
            'units': units, 'tags': tags(component),
        }
        params.update(extra)
        return client.call('item.create', params)['itemids'][0]

    cpu_walk = snmp_item('CPU: hrProcessorLoad walk', 'sophos.cpu.walk',
                         'walk[1.3.6.1.2.1.25.3.3.1.2]', 4, '1m',
                         component='cpu', history='1d')
    client.call('item.create', {
        'hostid': templateid, 'name': 'CPU utilization', 'key_': 'sophos.cpu.util',
        'type': DEPENDENT, 'master_itemid': cpu_walk, 'value_type': FLOAT,
        'units': '%', 'tags': tags('cpu'),
        'preprocessing': [{'type': PREPROC_JS, 'params': CPU_AVG_JS,
                           'error_handler': 0, 'error_handler_params': ''}],
    })

    snmp_item('Memory utilization', 'sophos.memory.util', f'get[{SFOS}.2.5.2.0]', FLOAT, '1m', '%', 'memory')
    snmp_item('Memory capacity', 'sophos.memory.capacity', f'get[{SFOS}.2.5.1.0]', UINT, '1h', 'MB', 'memory')
    snmp_item('Swap utilization', 'sophos.swap.util', f'get[{SFOS}.2.5.4.0]', FLOAT, '5m', '%', 'memory')
    snmp_item('Disk utilization', 'sophos.disk.util', f'get[{SFOS}.2.4.2.0]', FLOAT, '5m', '%', 'storage')
    snmp_item('Disk capacity', 'sophos.disk.capacity', f'get[{SFOS}.2.4.1.0]', UINT, '1h', 'MB', 'storage')
    snmp_item('Live users', 'sophos.live.users', f'get[{SFOS}.2.6.0]', UINT, '1m', '', 'users')
    snmp_item('Firmware version', 'sophos.firmware', f'get[{SFOS}.1.3.0]', CHAR, '1h')

    for idx, key, label in LICENCES:
        snmp_item(f'Licence {label}: status', f'sophos.license.status[{key}]',
                  f'get[{SFOS}.5.{idx}.1.0]', UINT, '1h', component='licence',
                  valuemapid=vm_ids['Sophos licence status'])
        snmp_item(f'Licence {label}: expiry', f'sophos.license.expiry[{key}]',
                  f'get[{SFOS}.5.{idx}.2.0]', CHAR, '1h', component='licence')

    ruleid = client.call('discoveryrule.create', {
        'hostid': templateid, 'name': 'IPsec VPN tunnel discovery',
        'key_': 'sophos.vpn.discovery', 'type': SNMP_AGENT, 'delay': '1h',
        'snmp_oid': f'discovery[{{#VPN_NAME}},{VPN_TABLE}.2]',
    })['itemids'][0]
    for col, key, label, vm in (
        (9, 'status', 'status', 'Sophos VPN connection status'),
        (10, 'activated', 'activated', 'Sophos VPN activated'),
    ):
        proto = {
            'hostid': templateid, 'ruleid': ruleid, 'type': SNMP_AGENT,
            'name': f'VPN {{#VPN_NAME}}: {label}',
            'key_': f'sophos.vpn.{key}[{{#SNMPINDEX}}]',
            'snmp_oid': f'get[{VPN_TABLE}.{col}.{{#SNMPINDEX}}]',
            'value_type': UINT, 'delay': '2m',
            'tags': [{'tag': 'component', 'value': 'vpn'},
                     {'tag': 'vpn', 'value': '{#VPN_NAME}'}],
        }
        proto['valuemapid'] = vm_ids[vm]
        client.call('itemprototype.create', proto)
    logger.info('Template items, licence items and VPN discovery created')


def link_to_sophos_hosts(client, templateid):
    items = client.call('item.get', {
        'output': ['lastvalue'], 'selectHosts': ['hostid', 'host'],
        'filter': {'key_': 'system.objectid[sysObjectID.0]'},
    }) or []
    hosts = [i['hosts'][0] for i in items
             if i.get('lastvalue', '').startswith(SOPHOS_SYSOBJECTID) and i.get('hosts')]
    if not hosts:
        logger.warning('No Sophos SFOS hosts found (sysObjectID .1.3.6.1.4.1.2604.5) -- nothing linked')
        return

    linked = client.call('host.get', {
        'output': ['hostid'], 'templateids': [templateid],
    }) or []
    linked_ids = {h['hostid'] for h in linked}
    todo = [h for h in hosts if h['hostid'] not in linked_ids]
    if todo:
        client.call('host.massadd', {
            'hosts': [{'hostid': h['hostid']} for h in todo],
            'templates': [{'templateid': templateid}],
        })
    for h in hosts:
        state = 'linked' if h in todo else 'already linked'
        logger.info(f"  {h['host']}: {state}")


def main():
    client = get_client()
    templateid, created = ensure_template(client)
    if created:
        try:
            populate_template(client, templateid)
        except Exception:
            # Don't leave a half-built template behind -- a re-run would see
            # it exists and skip populating it.
            logger.error('Populating template failed -- deleting it so a re-run starts clean')
            client.call('template.delete', [templateid])
            raise
    link_to_sophos_hosts(client, templateid)


if __name__ == '__main__':
    main()
