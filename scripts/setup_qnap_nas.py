#!/usr/bin/env python3
"""
QNAP NAS monitoring -- volume capacity, disk health/temperature, fans, CPU
and memory, none of which "Generic by SNMP" collects.

SGT-NAS (TS-432PXU-RP, QTS 5.0.1) answers both the current QNAP MIB
(.1.3.6.1.4.1.55062) and the legacy one (.1.3.6.1.4.1.24681); every OID
below was confirmed with snmpwalk against it before being added. The NAS's
SNMP agent is slow (~10s per request), so each table is read with ONE
walk[] item (30s timeout) and everything else is a dependent item.

What it does:
  - Creates template "QNAP NAS by SNMP (custom)" (if missing):
      CPU utilization (legacy MIB), memory utilization (HOST-RESOURCES)
      Volume discovery  -> total / free / used % / status
      Disk discovery    -> temperature / SMART status / capacity
      Fan discovery     -> speed
  - Links it to every host whose sysObjectID is QNAP (.1.3.6.1.4.1.55062 or
    .1.3.6.1.4.1.24681), alongside its existing template.

Deliberately creates NO triggers -- this only adds data.

Idempotent: safe to re-run (skips anything that already exists).
Run: docker compose run --rm zabbix-automation python setup_qnap_nas.py
"""

from zbx_client import get_client, logger

TEMPLATE_HOST = 'QNAP NAS by SNMP custom'
TEMPLATE_NAME = 'QNAP NAS by SNMP (custom)'
TEMPLATE_GROUP = 'Templates/SAN'
QNAP_SYSOBJECTIDS = ('.1.3.6.1.4.1.55062', '.1.3.6.1.4.1.24681')

Q = '1.3.6.1.4.1.55062.1'
DISK_T = f'{Q}.10.2.1'
VOL_T = f'{Q}.10.9.1'
FAN_T = f'{Q}.12.9.1'
HR_STORAGE = '1.3.6.1.2.1.25.2.3.1'

SNMP_AGENT, DEPENDENT, CALCULATED = 20, 18, 15
FLOAT, CHAR, UINT, TEXT = 0, 1, 3, 4
PP_MULTIPLIER, PP_REGEX, PP_JS, PP_WALK_VALUE, PP_WALK_TO_JSON = 1, 5, 21, 28, 29
TIMEOUT = '30s'
MEM_UTIL_FORMULA = ('100*(last(//qnap.memory.used)-last(//qnap.memory.buffers)'
                    '-last(//qnap.memory.cached))/last(//qnap.memory.size)')

SMART_JS = "return /^good/i.test(value.trim()) ? 1 : 0;"
VOL_STATUS_JS = ("var v = value.trim();\n"
                 "if (/^ready/i.test(v)) return 1;\n"
                 "if (/^warning/i.test(v)) return 2;\n"
                 "return 3;")

VALUEMAPS = {
    'QNAP SMART status': [('1', 'Good'), ('0', 'Not good')],
    'QNAP volume status': [('1', 'Ready'), ('2', 'Warning'), ('3', 'Error / other')],
}


def pp(ptype, params):
    return {'type': ptype, 'params': params, 'error_handler': 0, 'error_handler_params': ''}


def walk_value(oid_col):
    return pp(PP_WALK_VALUE, f'{oid_col}.{{#SNMPINDEX}}\n0')


def walk_to_json(*fields):
    return pp(PP_WALK_TO_JSON, '\n'.join(f'{macro}\n{oid}\n0' for macro, oid in fields))


def ensure_template(client):
    existing = client.call('template.get', {'output': ['templateid'], 'filter': {'host': [TEMPLATE_HOST]}})
    if existing:
        logger.info(f"Template '{TEMPLATE_NAME}' already exists")
        return existing[0]['templateid'], False
    groups = client.call('templategroup.get', {'output': ['groupid'], 'filter': {'name': [TEMPLATE_GROUP]}})
    groupid = groups[0]['groupid'] if groups else \
        client.call('templategroup.create', {'name': TEMPLATE_GROUP})['groupids'][0]
    templateid = client.call('template.create', {
        'host': TEMPLATE_HOST, 'name': TEMPLATE_NAME, 'groups': [{'groupid': groupid}],
        'description': 'QNAP MIB (55062 + legacy 24681) + HOST-RESOURCES memory. '
                       'Created by scripts/setup_qnap_nas.py.',
    })['templateids'][0]
    logger.info(f"Created template '{TEMPLATE_NAME}' ({templateid})")
    return templateid, True


def populate_template(client, tid):
    vm = {name: client.call('valuemap.create', {
        'hostid': tid, 'name': name,
        'mappings': [{'value': v, 'newvalue': n} for v, n in maps]})['valuemapids'][0]
        for name, maps in VALUEMAPS.items()}

    def item(**kw):
        kw.setdefault('hostid', tid)
        return client.call('item.create', kw)['itemids'][0]

    def tags(component):
        return [{'tag': 'component', 'value': component}]

    # CPU (legacy MIB returns e.g. "0.9 %")
    item(name='CPU utilization', key_='qnap.cpu.util', type=SNMP_AGENT, delay='1m', timeout=TIMEOUT,
         snmp_oid='get[1.3.6.1.4.1.24681.1.2.1.0]', value_type=FLOAT, units='%', tags=tags('cpu'),
         preprocessing=[pp(PP_REGEX, '([0-9.]+)\n\\1')])

    # Memory: HOST-RESOURCES hrStorage index 1 = "Physical memory"
    item(name='Memory: total (units)', key_='qnap.memory.size', type=SNMP_AGENT, delay='1h',
         timeout=TIMEOUT, snmp_oid=f'get[{HR_STORAGE}.5.1]', value_type=UINT, tags=tags('memory'))
    item(name='Memory: used (units)', key_='qnap.memory.used', type=SNMP_AGENT, delay='1m',
         timeout=TIMEOUT, snmp_oid=f'get[{HR_STORAGE}.6.1]', value_type=UINT, tags=tags('memory'))
    # "Physical memory" used includes page cache/buffers (hrStorage 6/7), which
    # would read ~95% on an idle NAS -- subtract them for real usage.
    item(name='Memory: buffers (units)', key_='qnap.memory.buffers', type=SNMP_AGENT, delay='1m',
         timeout=TIMEOUT, snmp_oid=f'get[{HR_STORAGE}.6.6]', value_type=UINT, tags=tags('memory'))
    item(name='Memory: cached (units)', key_='qnap.memory.cached', type=SNMP_AGENT, delay='1m',
         timeout=TIMEOUT, snmp_oid=f'get[{HR_STORAGE}.6.7]', value_type=UINT, tags=tags('memory'))
    item(name='Memory utilization', key_='qnap.memory.util', type=CALCULATED, delay='1m',
         params=MEM_UTIL_FORMULA, value_type=FLOAT, units='%', tags=tags('memory'))

    masters = {}
    for key, name, oid in (('qnap.volume.walk', 'Volume table walk', VOL_T),
                           ('qnap.disk.walk', 'Disk table walk', DISK_T),
                           ('qnap.fan.walk', 'Fan table walk', FAN_T)):
        masters[key] = item(name=name, key_=key, type=SNMP_AGENT, delay='5m', timeout=TIMEOUT,
                            snmp_oid=f'walk[{oid}]', value_type=TEXT, history='0', trends='0',
                            tags=tags('raw'))

    def lld(name, key, master, fields):
        return client.call('discoveryrule.create', {
            'hostid': tid, 'name': name, 'key_': key, 'type': DEPENDENT,
            'master_itemid': masters[master], 'preprocessing': [walk_to_json(*fields)],
        })['itemids'][0]

    def proto(rule, master, **kw):
        kw.update(hostid=tid, ruleid=rule, type=DEPENDENT, master_itemid=masters[master])
        client.call('itemprototype.create', kw)

    # Volumes
    r = lld('Volume discovery', 'qnap.volume.discovery', 'qnap.volume.walk',
            [('{#VOLNAME}', f'{VOL_T}.8')])
    vt = [{'tag': 'component', 'value': 'storage'}, {'tag': 'volume', 'value': '{#VOLNAME}'}]
    proto(r, 'qnap.volume.walk', name='Volume {#VOLNAME}: Space total', key_='qnap.volume.total[{#SNMPINDEX}]',
          value_type=UINT, units='B', tags=vt,
          preprocessing=[walk_value(f'{VOL_T}.3'), pp(PP_MULTIPLIER, '1024')])
    proto(r, 'qnap.volume.walk', name='Volume {#VOLNAME}: Space free', key_='qnap.volume.free[{#SNMPINDEX}]',
          value_type=UINT, units='B', tags=vt,
          preprocessing=[walk_value(f'{VOL_T}.4'), pp(PP_MULTIPLIER, '1024')])
    proto(r, 'qnap.volume.walk', name='Volume {#VOLNAME}: Status', key_='qnap.volume.status[{#SNMPINDEX}]',
          value_type=UINT, valuemapid=vm['QNAP volume status'], tags=vt,
          preprocessing=[walk_value(f'{VOL_T}.5'), pp(PP_JS, VOL_STATUS_JS)])
    client.call('itemprototype.create', {
        'hostid': tid, 'ruleid': r, 'type': CALCULATED, 'delay': '5m',
        'name': 'Volume {#VOLNAME}: Space used %', 'key_': 'qnap.volume.pused[{#SNMPINDEX}]',
        'params': '100*(1-last(//qnap.volume.free[{#SNMPINDEX}])/last(//qnap.volume.total[{#SNMPINDEX}]))',
        'value_type': FLOAT, 'units': '%', 'tags': vt})

    # Disks
    r = lld('Disk discovery', 'qnap.disk.discovery', 'qnap.disk.walk',
            [('{#DISKMODEL}', f'{DISK_T}.4'), ('{#DISKSERIAL}', f'{DISK_T}.5')])
    dt = [{'tag': 'component', 'value': 'disk'}, {'tag': 'disk', 'value': '{#SNMPINDEX}'}]
    proto(r, 'qnap.disk.walk', name='Disk {#SNMPINDEX}: Temperature', key_='qnap.disk.temp[{#SNMPINDEX}]',
          value_type=FLOAT, units='°C', tags=dt, preprocessing=[walk_value(f'{DISK_T}.8')],
          description='{#DISKMODEL} S/N {#DISKSERIAL}')
    proto(r, 'qnap.disk.walk', name='Disk {#SNMPINDEX}: SMART status', key_='qnap.disk.smart[{#SNMPINDEX}]',
          value_type=UINT, valuemapid=vm['QNAP SMART status'], tags=dt,
          preprocessing=[walk_value(f'{DISK_T}.7'), pp(PP_JS, SMART_JS)])
    proto(r, 'qnap.disk.walk', name='Disk {#SNMPINDEX}: Capacity', key_='qnap.disk.capacity[{#SNMPINDEX}]',
          value_type=UINT, units='B', tags=dt, preprocessing=[walk_value(f'{DISK_T}.9')])

    # Fans
    r = lld('Fan discovery', 'qnap.fan.discovery', 'qnap.fan.walk', [('{#FANNAME}', f'{FAN_T}.2')])
    proto(r, 'qnap.fan.walk', name='Fan {#FANNAME}: Speed', key_='qnap.fan.speed[{#SNMPINDEX}]',
          value_type=UINT, units='rpm', tags=[{'tag': 'component', 'value': 'fan'}],
          preprocessing=[walk_value(f'{FAN_T}.3')])
    logger.info('Template items and discovery rules created')


def link_to_qnap_hosts(client, templateid):
    items = client.call('item.get', {
        'output': ['lastvalue'], 'selectHosts': ['hostid', 'host'],
        'filter': {'key_': 'system.objectid[sysObjectID.0]'},
    }) or []
    hosts = [i['hosts'][0] for i in items
             if i.get('lastvalue', '').startswith(QNAP_SYSOBJECTIDS) and i.get('hosts')]
    if not hosts:
        logger.warning('No QNAP hosts found by sysObjectID -- nothing linked')
        return
    linked = {h['hostid'] for h in client.call('host.get', {'output': ['hostid'], 'templateids': [templateid]}) or []}
    todo = [h for h in hosts if h['hostid'] not in linked]
    if todo:
        client.call('host.massadd', {'hosts': [{'hostid': h['hostid']} for h in todo],
                                     'templates': [{'templateid': templateid}]})
    for h in hosts:
        logger.info(f"  {h['host']}: {'linked' if h in todo else 'already linked'}")


def main():
    client = get_client()
    templateid, created = ensure_template(client)
    if created:
        try:
            populate_template(client, templateid)
        except Exception:
            logger.error('Populating template failed -- deleting it so a re-run starts clean')
            client.call('template.delete', [templateid])
            raise
    link_to_qnap_hosts(client, templateid)


if __name__ == '__main__':
    main()
