#!/usr/bin/env python3
"""
Hikvision NVR monitoring over ISAPI (HTTP, digest auth) -- everything the
NVR's SNMP tree doesn't give us:

    - NVR reachable / uptime / restarted
    - CPU %, memory %
    - per camera (LLD): online/offline, recording yes/no
    - per HDD (LLD): health status, capacity, free, utilization %

Needs a read-only user on each NVR with "Remote: Log Search/Interrogate
Working Status" ticked (that permission is what ISAPI /System/workingstatus
checks). No password is stored in this repo: it comes from .env and is
written to Zabbix as a SECRET host macro.

.env:
    NVR_ISAPI_HOSTS=PATNA CCTV            # Zabbix host names, comma-separated
    NVR_ISAPI_USER=zabbix_monitor
    NVR_ISAPI_PASSWORD=...
    NVR_ISAPI_PORT=80                     # optional, default 80

What it does (idempotent -- re-run any time, e.g. after adding a branch to
NVR_ISAPI_HOSTS):
  1. Imports/updates the template "Hikvision NVR by ISAPI" via
     configuration.import (--dry-run uses configuration.importcompare).
  2. Links it to each host in NVR_ISAPI_HOSTS and sets host macros:
     {$NVR.ISAPI.ADDR} (from the host's own interface IP), {$NVR.ISAPI.PORT},
     {$NVR.ISAPI.USER}, {$NVR.ISAPI.PASSWORD} (secret).

Alert timing (template macros, override per host/channel if needed):
    {$NVR.NODATA.PERIOD}=10m          NVR unreachable over ISAPI
    {$NVR.CAMERA.OFFLINE.PERIOD}=10m  camera offline
    {$NVR.RECORD.PERIOD}=30m          camera online but not recording
    CPU / memory reuse the server thresholds' {$THR.*.WARN} + {$THR.SUSTAIN}
    (see setup_thresholds.py).
A channel that is deliberately not recorded can be excluded with a host
macro {$NVR.RECORD.CHECK:"<channel no>"}=0.

HDD utilization is collected but NOT alerted on: NVRs run in overwrite
mode, so a full disk (100%) is normal. A disk that isn't "ok"/"idle" IS
alerted on.

Run: docker compose run --rm zabbix-automation python setup_nvr_isapi.py [--dry-run]
"""

import json
import os
import sys
import uuid

from zbx_client import get_client, logger

DRY_RUN = '--dry-run' in sys.argv

TEMPLATE = 'Hikvision NVR by ISAPI'
GROUP = 'Templates/Video surveillance'
T = f'/{TEMPLATE}'

HOSTS = [h.strip() for h in os.environ.get('NVR_ISAPI_HOSTS', '').split(',') if h.strip()]
USER = os.environ.get('NVR_ISAPI_USER', '').strip()
PASSWORD = os.environ.get('NVR_ISAPI_PASSWORD', '')
PORT = os.environ.get('NVR_ISAPI_PORT', '').strip() or '80'


def uid(name):
    """Stable UUID per template element, so re-imports update in place.
    Zabbix only accepts v4-formatted UUIDs, so the deterministic uuid5 hash
    gets v4 version/variant bits."""
    h = uuid.uuid5(uuid.NAMESPACE_URL, f'zabbix-stack/{TEMPLATE}/{name}')
    return uuid.UUID(bytes=h.bytes, version=4).hex


def http_item(name, key, path, delay, preprocessing=None, **extra):
    return {
        'uuid': uid(key), 'name': name, 'type': 'HTTP_AGENT', 'key': key,
        'delay': delay, 'history': '1h', 'value_type': 'TEXT', 'trends': '0',
        'url': 'http://{$NVR.ISAPI.ADDR}:{$NVR.ISAPI.PORT}' + path,
        'authtype': 'DIGEST', 'username': '{$NVR.ISAPI.USER}', 'password': '{$NVR.ISAPI.PASSWORD}',
        'timeout': '{$NVR.ISAPI.TIMEOUT}',
        'preprocessing': preprocessing or [],
        'tags': [{'tag': 'component', 'value': 'raw'}],
        **extra,
    }


def dep_item(name, key, master, pre, value_type='FLOAT', units='', component='system', **extra):
    item = {
        'uuid': uid(key), 'name': name, 'type': 'DEPENDENT', 'key': key, 'delay': '0',
        'value_type': value_type, 'units': units, 'master_item': {'key': master},
        'preprocessing': pre, 'tags': [{'tag': 'component', 'value': component}], **extra,
    }
    if value_type in ('TEXT', 'CHAR'):
        item['trends'] = '0'
    return item


def jsonpath(p):
    return {'type': 'JSONPATH', 'parameters': [p]}


def xpath(p):
    return {'type': 'XMLPATH', 'parameters': [p]}


def discard_unchanged(hb='1h'):
    return {'type': 'DISCARD_UNCHANGED_HEARTBEAT', 'parameters': [hb]}


# /ISAPI/ContentMgmt/Storage/hdd is XML with a default namespace; turn the
# <hdd> blocks into plain JSON so both LLD and item prototypes can JSONPath it.
HDD_XML_TO_JSON = r"""
var out = [], blocks = value.match(/<hdd[\s>][\s\S]*?<\/hdd>/g) || [];
function tag(b, t) { var m = b.match(new RegExp('<' + t + '>([^<]*)</' + t + '>')); return m ? m[1] : ''; }
for (var i = 0; i < blocks.length; i++) {
    var cap = parseFloat(tag(blocks[i], 'capacity')) || 0, free = parseFloat(tag(blocks[i], 'freeSpace')) || 0;
    out.push({id: tag(blocks[i], 'id'), name: tag(blocks[i], 'hddName'), status: tag(blocks[i], 'status'),
              capacity: cap * 1048576, free: free * 1048576,
              pused: cap > 0 ? Math.round((cap - free) / cap * 10000) / 100 : 0});
}
return JSON.stringify(out);
"""

MEM_UTIL = r"""
var u = parseFloat((value.match(/<memoryUsage>\s*([\d.]+)/) || [])[1]),
    a = parseFloat((value.match(/<memoryAvailable>\s*([\d.]+)/) || [])[1]);
if (isNaN(u) || isNaN(a) || u + a <= 0) throw 'memoryUsage/memoryAvailable not found';
return Math.round(u / (u + a) * 10000) / 100;
"""

CHANNEL_LLD = r"""
var ch = JSON.parse(value).ChanStatusList.ChanStatus || [];
return JSON.stringify(ch.map(function (c) { return {'{#CHNO}': String(c.chanNo), '{#CHNAME}': c.name || ('Channel ' + c.chanNo)}; }));
"""

HDD_LLD = r"""
return JSON.stringify(JSON.parse(value).map(function (h) { return {'{#HDDID}': h.id, '{#HDDNAME}': h.name || ('hdd' + h.id)}; }));
"""


def build_template():
    items = [
        http_item('NVR: Get system status', 'nvr.isapi.status', '/ISAPI/System/status', '1m'),
        http_item('NVR: Get channel working status', 'nvr.isapi.chanstatus',
                  '/ISAPI/System/workingstatus/chanStatus?format=json', '1m'),
        http_item('NVR: Get HDD list', 'nvr.isapi.hdd', '/ISAPI/ContentMgmt/Storage/hdd', '5m',
                  [{'type': 'JAVASCRIPT', 'parameters': [HDD_XML_TO_JSON]}]),
        http_item('NVR: Get device info', 'nvr.isapi.deviceinfo', '/ISAPI/System/deviceInfo', '1h'),

        dep_item('NVR: Uptime', 'nvr.uptime', 'nvr.isapi.status',
                 [xpath("number(//*[local-name()='deviceUpTime'])")], 'UNSIGNED', 'uptime',
                 triggers=[
                     {'uuid': uid('trg-unreachable'), 'priority': 'HIGH',
                      'name': 'NVR: Not reachable over ISAPI for {$NVR.NODATA.PERIOD}',
                      'expression': f'nodata({T}/nvr.uptime,{{$NVR.NODATA.PERIOD}})=1',
                      'description': 'No answer from /ISAPI/System/status. NVR is down, the link is down, '
                                     'or the zabbix_monitor login/permission changed.',
                      'tags': [{'tag': 'scope', 'value': 'availability'}]},
                     {'uuid': uid('trg-restarted'), 'priority': 'WARNING',
                      'name': 'NVR: Restarted (uptime < 10m)',
                      'expression': f'last({T}/nvr.uptime)<600',
                      'manual_close': 'YES'},
                 ]),
        dep_item('NVR: CPU utilization', 'nvr.cpu.util', 'nvr.isapi.status',
                 [xpath("number(//*[local-name()='cpuUtilization'])")], units='%',
                 triggers=[{'uuid': uid('trg-cpu'), 'priority': 'AVERAGE',
                            'name': 'NVR: CPU utilization over {$THR.CPU.WARN}% for {$THR.SUSTAIN}',
                            'expression': f'min({T}/nvr.cpu.util,{{$THR.SUSTAIN}})>={{$THR.CPU.WARN}}',
                            'recovery_mode': 'RECOVERY_EXPRESSION',
                            'recovery_expression': f'max({T}/nvr.cpu.util,{{$THR.RECOVER}})<{{$THR.CPU.WARN}}',
                            'dependencies': [{'name': 'NVR: Not reachable over ISAPI for {$NVR.NODATA.PERIOD}',
                                              'expression': f'nodata({T}/nvr.uptime,{{$NVR.NODATA.PERIOD}})=1'}]}]),
        dep_item('NVR: Memory utilization', 'nvr.memory.util', 'nvr.isapi.status',
                 [{'type': 'JAVASCRIPT', 'parameters': [MEM_UTIL]}], units='%', component='memory',
                 triggers=[{'uuid': uid('trg-mem'), 'priority': 'AVERAGE',
                            'name': 'NVR: Memory utilization over {$THR.MEMORY.WARN}% for {$THR.SUSTAIN}',
                            'expression': f'min({T}/nvr.memory.util,{{$THR.SUSTAIN}})>={{$THR.MEMORY.WARN}}',
                            'recovery_mode': 'RECOVERY_EXPRESSION',
                            'recovery_expression': f'max({T}/nvr.memory.util,{{$THR.RECOVER}})<{{$THR.MEMORY.WARN}}',
                            # same as CPU: no memory alert while the NVR is unreachable
                            'dependencies': [{'name': 'NVR: Not reachable over ISAPI for {$NVR.NODATA.PERIOD}',
                                              'expression': f'nodata({T}/nvr.uptime,{{$NVR.NODATA.PERIOD}})=1'}]}]),
        dep_item('NVR: Model', 'nvr.model', 'nvr.isapi.deviceinfo',
                 [xpath("string(//*[local-name()='model'])"), discard_unchanged('1d')], 'CHAR',
                 component='inventory', inventory_link='MODEL'),
        dep_item('NVR: Serial number', 'nvr.serial', 'nvr.isapi.deviceinfo',
                 [xpath("string(//*[local-name()='serialNumber'])"), discard_unchanged('1d')], 'CHAR',
                 component='inventory', inventory_link='SERIALNO_A'),
        dep_item('NVR: Firmware version', 'nvr.firmware', 'nvr.isapi.deviceinfo',
                 [xpath("concat(//*[local-name()='firmwareVersion'], ' ', //*[local-name()='firmwareReleasedDate'])"),
                  discard_unchanged('1d')], 'CHAR', component='inventory', inventory_link='OS'),
    ]

    unreachable_dep = [{'name': 'NVR: Not reachable over ISAPI for {$NVR.NODATA.PERIOD}',
                        'expression': f'nodata({T}/nvr.uptime,{{$NVR.NODATA.PERIOD}})=1'}]
    offline_name = 'NVR: Camera [{#CHNAME}] is offline for {$NVR.CAMERA.OFFLINE.PERIOD}'
    offline_expr = f'max({T}/nvr.channel.online[{{#CHNO}}],{{$NVR.CAMERA.OFFLINE.PERIOD}})=0'

    channel_rule = {
        'uuid': uid('lld-channels'), 'name': 'Camera channel discovery', 'type': 'DEPENDENT',
        'key': 'nvr.channel.discovery', 'delay': '0', 'master_item': {'key': 'nvr.isapi.chanstatus'},
        'lifetime': '7d', 'enabled_lifetime_type': 'DISABLE_NEVER',
        'preprocessing': [{'type': 'JAVASCRIPT', 'parameters': [CHANNEL_LLD]}, discard_unchanged('1h')],
        'item_prototypes': [
            dep_item('Camera [{#CHNAME}]: Online', 'nvr.channel.online[{#CHNO}]', 'nvr.isapi.chanstatus',
                     [jsonpath('$.ChanStatusList.ChanStatus[?(@.chanNo=={#CHNO})].online.first()')],
                     'UNSIGNED', component='camera', valuemap={'name': 'NVR camera online'},
                     trigger_prototypes=[{'uuid': uid('trg-cam-offline'), 'priority': 'AVERAGE',
                                'name': offline_name, 'expression': offline_expr,
                                'dependencies': unreachable_dep}]),
            dep_item('Camera [{#CHNAME}]: Recording', 'nvr.channel.record[{#CHNO}]', 'nvr.isapi.chanstatus',
                     [jsonpath('$.ChanStatusList.ChanStatus[?(@.chanNo=={#CHNO})].record.first()')],
                     'UNSIGNED', component='recording', valuemap={'name': 'NVR camera recording'}),
            dep_item('Camera [{#CHNAME}]: Bitrate', 'nvr.channel.bitrate[{#CHNO}]', 'nvr.isapi.chanstatus',
                     [jsonpath('$.ChanStatusList.ChanStatus[?(@.chanNo=={#CHNO})].bitRate.first()')],
                     'UNSIGNED', 'bps', component='camera'),
        ],
        'trigger_prototypes': [
            {'uuid': uid('trg-not-recording'), 'priority': 'HIGH',
             'name': 'NVR: Camera [{#CHNAME}] not recording for {$NVR.RECORD.PERIOD}',
             'expression': (f'max({T}/nvr.channel.record[{{#CHNO}}],{{$NVR.RECORD.PERIOD}})=0'
                            f' and last({T}/nvr.channel.online[{{#CHNO}}])=1'
                            ' and {$NVR.RECORD.CHECK:"{#CHNO}"}=1'),
             'description': 'Camera is online but the NVR is not writing its video. Check the channel\'s '
                            'recording schedule (Storage > Schedule Settings) and HDD. If this channel is '
                            'intentionally not recorded, set host macro {$NVR.RECORD.CHECK:"<channel>"}=0.',
             'dependencies': unreachable_dep,
             'tags': [{'tag': 'component', 'value': 'recording'}]},
        ],
    }

    hdd_rule = {
        'uuid': uid('lld-hdd'), 'name': 'HDD discovery', 'type': 'DEPENDENT',
        'key': 'nvr.hdd.discovery', 'delay': '0', 'master_item': {'key': 'nvr.isapi.hdd'},
        'lifetime': '7d', 'enabled_lifetime_type': 'DISABLE_NEVER',
        'preprocessing': [{'type': 'JAVASCRIPT', 'parameters': [HDD_LLD]}, discard_unchanged('1h')],
        'item_prototypes': [
            dep_item('HDD [{#HDDNAME}]: Status', 'nvr.hdd.status[{#HDDID}]', 'nvr.isapi.hdd',
                     [jsonpath("$[?(@.id=='{#HDDID}')].status.first()")], 'CHAR', component='storage',
                     trigger_prototypes=[{'uuid': uid('trg-hdd'), 'priority': 'HIGH',
                                'name': 'NVR: HDD [{#HDDNAME}] status is not OK: {ITEM.LASTVALUE1}',
                                'expression': (f'count({T}/nvr.hdd.status[{{#HDDID}}],#2,"iregexp",'
                                               '"^(ok|idle|sleep)$")=0'),
                                'description': 'Hikvision HDD states other than ok/idle mean recording is at risk: '
                                               'error, unformatted, smartFailed, mismatch, offline, notexist...',
                                'dependencies': unreachable_dep}]),
            dep_item('HDD [{#HDDNAME}]: Capacity', 'nvr.hdd.capacity[{#HDDID}]', 'nvr.isapi.hdd',
                     [jsonpath("$[?(@.id=='{#HDDID}')].capacity.first()")], 'UNSIGNED', 'B', component='storage'),
            dep_item('HDD [{#HDDNAME}]: Free space', 'nvr.hdd.free[{#HDDID}]', 'nvr.isapi.hdd',
                     [jsonpath("$[?(@.id=='{#HDDID}')].free.first()")], 'UNSIGNED', 'B', component='storage'),
            dep_item('HDD [{#HDDNAME}]: Utilization', 'nvr.hdd.pused[{#HDDID}]', 'nvr.isapi.hdd',
                     [jsonpath("$[?(@.id=='{#HDDID}')].pused.first()")], units='%', component='storage'),
        ],
    }

    return {'zabbix_export': {
        'version': '7.4',
        'template_groups': [{'uuid': uid('group'), 'name': GROUP}],
        'templates': [{
            'uuid': uid('template'), 'template': TEMPLATE, 'name': TEMPLATE,
            'description': 'Hikvision NVR over ISAPI (digest auth): uptime, CPU, memory, per-camera '
                           'online/recording, per-HDD health/usage. Managed by scripts/setup_nvr_isapi.py.',
            'groups': [{'name': GROUP}],
            'items': items,
            'discovery_rules': [channel_rule, hdd_rule],
            'tags': [{'tag': 'class', 'value': 'cctv'}],
            'macros': [
                {'macro': '{$NVR.ISAPI.ADDR}', 'value': '', 'description': 'Set per host (NVR IP/hostname)'},
                {'macro': '{$NVR.ISAPI.PORT}', 'value': '80'},
                {'macro': '{$NVR.ISAPI.USER}', 'value': ''},
                {'macro': '{$NVR.ISAPI.PASSWORD}', 'value': '', 'type': 'SECRET_TEXT'},
                {'macro': '{$NVR.ISAPI.TIMEOUT}', 'value': '15s'},
                {'macro': '{$NVR.NODATA.PERIOD}', 'value': '10m'},
                {'macro': '{$NVR.CAMERA.OFFLINE.PERIOD}', 'value': '10m'},
                {'macro': '{$NVR.RECORD.PERIOD}', 'value': '30m'},
                {'macro': '{$NVR.RECORD.CHECK}', 'value': '1',
                 'description': 'Set {$NVR.RECORD.CHECK:"<channel>"}=0 on a host to skip that channel'},
            ],
            'valuemaps': [
                {'uuid': uid('vm-online'), 'name': 'NVR camera online',
                 'mappings': [{'value': '0', 'newvalue': 'Offline'}, {'value': '1', 'newvalue': 'Online'}]},
                {'uuid': uid('vm-record'), 'name': 'NVR camera recording',
                 'mappings': [{'value': '0', 'newvalue': 'Not recording'}, {'value': '1', 'newvalue': 'Recording'}]},
            ],
        }],
    }}


RULES = {
    'template_groups': {'createMissing': True, 'updateExisting': True},
    'templates': {'createMissing': True, 'updateExisting': True},
    'items': {'createMissing': True, 'updateExisting': True, 'deleteMissing': True},
    'discoveryRules': {'createMissing': True, 'updateExisting': True, 'deleteMissing': True},
    'triggers': {'createMissing': True, 'updateExisting': True, 'deleteMissing': True},
    'valueMaps': {'createMissing': True, 'updateExisting': True, 'deleteMissing': True},
    'templateLinkage': {'createMissing': True},
}


def set_host_macros(client, host, wanted):
    existing = {m['macro']: m for m in client.call('usermacro.get', {
        'output': ['hostmacroid', 'macro', 'value', 'type'], 'hostids': [host['hostid']]}) or []}
    for macro, (value, mtype) in wanted.items():
        cur = existing.get(macro)
        # Secret macro values aren't returned by the API -- always rewrite them.
        if cur and mtype == 0 and cur['value'] == value and str(cur['type']) == '0':
            continue
        shown = '******' if mtype == 1 else value
        logger.info(f"{'[DRY-RUN] ' if DRY_RUN else ''}  {host['name']}: {macro} = {shown}")
        if DRY_RUN:
            continue
        if cur:
            client.call('usermacro.update', {'hostmacroid': cur['hostmacroid'], 'value': value, 'type': mtype})
        else:
            client.call('usermacro.create', {'hostid': host['hostid'], 'macro': macro, 'value': value, 'type': mtype})


def main():
    client = get_client()
    source = json.dumps(build_template())

    if DRY_RUN:
        diff = client.call('configuration.importcompare', {'format': 'json', 'source': source, 'rules': RULES})
        logger.info(f"[DRY-RUN] Template import diff: {json.dumps(diff)[:3000]}")
    else:
        client.call('configuration.import', {'format': 'json', 'source': source, 'rules': RULES})
        logger.info(f"Template '{TEMPLATE}' imported/updated")

    if not HOSTS:
        logger.info("NVR_ISAPI_HOSTS is empty -- template only, no hosts linked.")
        return
    if not USER or not PASSWORD:
        raise SystemExit("NVR_ISAPI_USER / NVR_ISAPI_PASSWORD must be set in .env")

    tpl = (client.call('template.get', {'output': ['templateid'], 'filter': {'host': TEMPLATE}}) or [None])[0]
    hosts = client.call('host.get', {'output': ['hostid', 'host', 'name'], 'filter': {'host': HOSTS},
                                     'selectInterfaces': ['ip', 'dns', 'useip', 'main'],
                                     'selectParentTemplates': ['templateid']}) or []
    missing = set(HOSTS) - {h['host'] for h in hosts}
    for name in sorted(missing):
        logger.warning(f"Host '{name}' not found in Zabbix -- skipped")

    for h in hosts:
        iface = next((i for i in h['interfaces'] if i['main'] == '1'), (h['interfaces'] or [None])[0])
        if not iface:
            logger.warning(f"Host '{h['name']}' has no interface to take the NVR address from -- skipped")
            continue
        addr = iface['ip'] if iface['useip'] == '1' else iface['dns']
        logger.info(f"{'[DRY-RUN] ' if DRY_RUN else ''}Host '{h['name']}' -> {addr}:{PORT}")
        set_host_macros(client, h, {
            '{$NVR.ISAPI.ADDR}': (addr, 0),
            '{$NVR.ISAPI.PORT}': (PORT, 0),
            '{$NVR.ISAPI.USER}': (USER, 0),
            '{$NVR.ISAPI.PASSWORD}': (PASSWORD, 1),
        })
        if tpl and tpl['templateid'] not in {t['templateid'] for t in h['parentTemplates']} and not DRY_RUN:
            client.call('host.massadd', {'hosts': [{'hostid': h['hostid']}],
                                         'templates': [{'templateid': tpl['templateid']}]})
            logger.info(f"  linked '{TEMPLATE}'")

    logger.info("NVR ISAPI setup complete." if not DRY_RUN else "Dry run complete -- nothing changed.")


if __name__ == '__main__':
    main()
