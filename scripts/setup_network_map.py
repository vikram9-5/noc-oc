#!/usr/bin/env python3
"""
Builds the Zabbix network map "Sysnet Network Overview" (Monitoring > Maps).

The switches expose no LLDP/CDP neighbour data, so real cabling can't be
read from Zabbix -- this is a LOGICAL map, laid out by subnet and device
naming:

    Internet ── Sophos FW1 (172.16.21.1) ── CORE SWITCH ── distribution/Wi-Fi switches, APs, HO CCTV
             └─ Sophos FW2 (172.16.16.1) ── SRV-CORE-SWITCH ── CET-* switches, ESXi, NAS, rack servers
    Branch NVRs (reached over the Internet), public websites, and all
    Windows/VM servers are grouped in their own zones.

Link styles: solid = firewall uplinks; DASHED = switch-to-switch link
inferred from name/subnet (verify on site and fix in the map editor or in
LINKS below). Every link turns bold RED when the downstream device's
availability trigger (ICMP/SNMP/agent unavailable) is in problem, and each
device icon shows its own problems (Average and above).

Hosts are placed by name/group; any host not matched lands in the servers
zone, so re-running after adding hosts keeps the map complete. Re-running
REPLACES the map's elements, links and shapes (manual edits in the UI are
overwritten -- make permanent changes here).

Run: docker compose run --rm zabbix-automation python setup_network_map.py
"""

import ipaddress
import re

from zbx_client import get_client, logger

MAP_NAME = 'Sysnet Network Overview'
WIDTH, HEIGHT = 2000, 1580

AVAILABILITY_RE = re.compile(
    r'unavailable by icmp|icmp ping|not available|no snmp data|unreachable|is down|not reachable', re.I)

# Zones: (title, x, y, width, height)
ZONES = {
    'branch': ('Branch CCTV - NVRs over Internet', 20, 20, 880, 250),
    'web': ('Public websites / certificates', 1220, 20, 760, 250),
    'lan': ('HO LAN / Wi-Fi / CCTV  -  172.16.21.0/24', 20, 430, 950, 620),
    'srv': ('HO server network  -  172.16.16.0/24', 1010, 430, 970, 620),
    'servers': ('Servers & VMs  -  10.20.30-31.x / 172.16.15.x', 20, 1090, 1960, 470),
}

# Fixed positions for the backbone (matched on visible host name).
FIXED = {
    'Sysnet HO Sophos Firewall 1': (470, 320, 'Firewall_(64)'),
    'Sysnet HO Sophos Firewall 2': (1470, 320, 'Firewall_(64)'),
    'ISP Internet Reachability': (1110, 90, 'Satellite_antenna_(48)'),
    'CORE SWITCH': (470, 480, 'Switch_(64)'),
    'DISTRIBUTION-DT-POINT': (190, 620, 'Switch_(48)'),
    'DIST-CAM-WIFI': (470, 620, 'Switch_(48)'),
    'DIST-CAM-WIFI-2': (730, 620, 'Switch_(48)'),
    'HO CCTV': (860, 480, 'Video_terminal_(48)'),
    'SRV-CORE-SWITCH': (1470, 480, 'Switch_(64)'),
    'CET-TF-CORE': (1090, 620, 'Switch_(48)'),
    'CET-SF-DIST1': (1360, 620, 'Switch_(48)'),
    'CET-SF-DIST2': (1560, 620, 'Switch_(48)'),
    'BSMT-NOC': (1800, 620, 'Switch_(48)'),
    'CET-TF-DIST1': (1040, 760, 'Switch_(48)'),
    'CET-TF-DIST2': (1180, 760, 'Switch_(48)'),
}

# (parent, child, inferred?) -- inferred links are drawn dashed.
LINKS = [
    ('@internet', 'Sysnet HO Sophos Firewall 1', False),
    ('@internet', 'Sysnet HO Sophos Firewall 2', False),
    ('@internet', 'ISP Internet Reachability', False),
    ('Sysnet HO Sophos Firewall 1', 'CORE SWITCH', False),
    ('Sysnet HO Sophos Firewall 2', 'SRV-CORE-SWITCH', False),
    ('CORE SWITCH', 'DISTRIBUTION-DT-POINT', True),
    ('CORE SWITCH', 'DIST-CAM-WIFI', True),
    ('CORE SWITCH', 'DIST-CAM-WIFI-2', True),
    ('SRV-CORE-SWITCH', 'CET-TF-CORE', True),
    ('SRV-CORE-SWITCH', 'CET-SF-DIST1', True),
    ('SRV-CORE-SWITCH', 'CET-SF-DIST2', True),
    ('SRV-CORE-SWITCH', 'BSMT-NOC', True),
    ('CET-TF-CORE', 'CET-TF-DIST1', True),
    ('CET-TF-CORE', 'CET-TF-DIST2', True),
]


def ip_key(h):
    try:
        return ipaddress.ip_address(h['ip'])
    except ValueError:
        return ipaddress.ip_address('255.255.255.255')


def classify(h):
    groups = h['groups']
    if h['name'] in FIXED:
        return 'fixed'
    if 'NVR' in groups:
        return 'branch'
    if 'Website' in groups:
        return 'web'
    if 'AP' in groups:
        return 'ap'
    if h['ip'].startswith('172.16.16.'):
        return 'srv-dev'
    return 'servers'


def grid(items, x0, y0, cols, dx, dy):
    return [(x0 + (i % cols) * dx, y0 + (i // cols) * dy) for i in range(len(items))]


def main():
    client = get_client()
    icons = {i['name']: i['imageid'] for i in client.call('image.get', {
        'output': ['imageid', 'name'], 'filter': {'imagetype': 1}})}

    raw = client.call('host.get', {'output': ['hostid', 'name'], 'filter': {'status': 0},
                                   'selectInterfaces': ['ip', 'main'], 'selectHostGroups': ['name']}) or []
    hosts = []
    for h in raw:
        main_if = next((i for i in h['interfaces'] if i['main'] == '1'), (h['interfaces'] or [{'ip': ''}])[0])
        hosts.append({'hostid': h['hostid'], 'name': h['name'], 'ip': main_if.get('ip', ''),
                      'groups': [g['name'] for g in h['hostgroups']]})
    buckets = {}
    for h in hosts:
        buckets.setdefault(classify(h), []).append(h)
    for b in buckets.values():
        b.sort(key=ip_key)

    placed = []  # (host, x, y, icon)
    for h in buckets.get('fixed', []):
        x, y, icon = FIXED[h['name']]
        placed.append((h, x, y, icon))
    for h, (x, y) in zip(buckets.get('branch', []), grid(buckets.get('branch', []), 70, 70, 5, 175, 110)):
        placed.append((h, x, y, 'Video_terminal_(48)'))
    for h, (x, y) in zip(buckets.get('web', []), grid(buckets.get('web', []), 1260, 70, 3, 240, 110)):
        placed.append((h, x, y, 'Cloud_(48)'))
    for h, (x, y) in zip(buckets.get('ap', []), grid(buckets.get('ap', []), 60, 780, 6, 150, 130)):
        placed.append((h, x, y, 'Satellite_antenna_(48)'))
    srv_dev = buckets.get('srv-dev', [])
    for h, (x, y) in zip(srv_dev, grid(srv_dev, 1340, 780, 4, 160, 130)):
        icon = 'Disk_array_2D_(48)' if 'storage' in h['groups'] else 'Server_(48)'
        placed.append((h, x, y, icon))
    servers = buckets.get('servers', [])
    for h, (x, y) in zip(servers, grid(servers, 60, 1150, 12, 160, 190)):
        icon = 'Zabbix_server_2D_(64)' if h['name'] in ('Zabbix server', 'Docker Host VM') else 'Server_(48)'
        placed.append((h, x, y, icon))

    selements, sel_of = [], {}
    selements.append({'selementid': '1', 'elementtype': 4, 'iconid_off': icons['Cloud_(96)'],
                      'label': 'Internet', 'x': 950, 'y': 50})
    sel_of['@internet'] = '1'
    for n, (h, x, y, icon) in enumerate(placed, start=2):
        sel_of[h['name']] = str(n)
        selements.append({
            'selementid': str(n), 'elementtype': 0, 'elements': [{'hostid': h['hostid']}],
            'iconid_off': icons.get(icon, icons['Server_(48)']),
            'label': '{HOST.NAME}\n{HOST.CONN}', 'x': x, 'y': y,
        })

    # Availability triggers per host, used to turn a link red.
    host_ids = [h['hostid'] for h, *_ in placed]
    avail = {}
    for t in client.call('trigger.get', {'output': ['triggerid', 'description'], 'hostids': host_ids,
                                         'selectHosts': ['hostid'], 'monitored': True}) or []:
        if AVAILABILITY_RE.search(t['description']):
            avail.setdefault(t['hosts'][0]['hostid'], []).append(t['triggerid'])
    hostid_of = {h['name']: h['hostid'] for h, *_ in placed}

    links = []
    for parent, child, inferred in LINKS:
        if parent not in sel_of or child not in sel_of:
            logger.warning(f"Link {parent} -> {child} skipped (host not on map)")
            continue
        triggers = [{'triggerid': tid, 'drawtype': 2, 'color': 'DD0000'}
                    for tid in avail.get(hostid_of.get(child), [])]
        links.append({
            'selementid1': sel_of[parent], 'selementid2': sel_of[child],
            'drawtype': 4 if inferred else 0, 'color': '2E7D32',
            # 7.4: trigger-driven colour needs indicator_type=1 (0 = static)
            'indicator_type': 1 if triggers else 0, 'linktriggers': triggers,
        })

    shapes = [{'type': 0, 'x': x, 'y': y, 'width': w, 'height': hgt, 'text': title,
               'font_size': 12, 'font_color': '1F4E79', 'text_halign': 1, 'text_valign': 1,
               'border_type': 1, 'border_width': 1, 'border_color': '8AA9C8', 'background_color': '',
               'zindex': 0}
              for title, x, y, w, hgt in ZONES.values()]
    shapes.append({'type': 0, 'x': 20, 'y': HEIGHT - 20, 'width': 1100, 'height': 18, 'font_size': 10,
                   'text': 'Logical map by subnet/naming. Solid = firewall uplink, dashed = inferred switch link. '
                           'Red link = downstream device unavailable. Managed by scripts/setup_network_map.py',
                   'font_color': '666666', 'text_halign': 1, 'border_type': 0, 'zindex': 1})

    payload = {
        'name': MAP_NAME, 'width': WIDTH, 'height': HEIGHT,
        'label_type': 0, 'label_location': 0, 'expand_macros': 1, 'highlight': 1,
        'markelements': 1, 'show_unack': 0, 'severity_min': 3, 'show_suppressed': 0,
        'selements': selements, 'links': links, 'shapes': shapes,
    }
    existing = client.call('map.get', {'output': ['sysmapid'], 'filter': {'name': MAP_NAME}})
    if existing:
        payload['sysmapid'] = existing[0]['sysmapid']
        client.call('map.update', payload)
        mapid = existing[0]['sysmapid']
        logger.info(f"Updated map '{MAP_NAME}' (id={mapid})")
    else:
        mapid = client.call('map.create', payload)['sysmapids'][0]
        logger.info(f"Created map '{MAP_NAME}' (id={mapid})")

    unplaced = {h['name'] for h in hosts} - {h['name'] for h, *_ in placed}
    logger.info(f"{len(placed)} hosts placed, {len(links)} links "
                f"({sum(1 for l in links if l['linktriggers'])} with availability colouring)"
                + (f"; not placed: {sorted(unplaced)}" if unplaced else ''))


if __name__ == '__main__':
    main()
