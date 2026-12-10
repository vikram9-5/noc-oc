#!/usr/bin/env python3
"""
NOC server thresholds: CPU / Memory / Disk, three levels each, and a
problem only opens once the breach has been SUSTAINED for 30 minutes.

    Resource   Warning   Critical   Disaster
    CPU          80%       90%        95%
    Memory       75%       85%        90%
    Disk         85%       90%        95%

Zabbix severities: Warning -> Average, Critical -> High, Disaster ->
Disaster. Warning is NOT mapped to Zabbix "Warning" because every alert
Action here (GLPI ticket, RCA, admin notify) filters on severity >= Average,
so a Zabbix-"Warning" problem would never raise a ticket or alert.

Why 30 minutes: the old triggers fired on a single sample (Windows CPU used
last()) or a 3-minute window (Windows memory) -- "Windows: Memory
utilization is high (Disaster)" alone re-fired 4,000+ times for one host in
16 days (see customer-portal/api/services/zabbix.py). Short spikes (backups,
AV scans, patching) are normal on servers; only a breach that holds for the
whole window is worth a ticket.

How it works:
  1. Thresholds + windows are GLOBAL MACROS ({$THR.CPU.WARN}, {$THR.SUSTAIN},
     ...), so the NOC can retune any value in Administration > Macros
     without re-running this, and override per host with a host macro of
     the same name (e.g. a DB server that should sit at 90% memory).
  2. On "Windows by Zabbix agent" and "Linux by Zabbix agent" it makes sure
     exactly one trigger exists per resource per level:
       problem:  min(item, {$THR.SUSTAIN}) >= threshold
                 -- min, not avg: EVERY sample in the last 30 min must be
                 over the line, so one idle minute doesn't hide a real
                 breach and one spike can't fake one.
       recovery: max(item, {$THR.RECOVER}) < threshold
                 -- must stay back under for 10 min before it resolves, so
                 a single dip doesn't close the problem/ticket and then
                 re-open it 30 min later.
     Existing triggers are ADOPTED and updated in place (same triggerid,
     so problem history/GLPI ticket links stay intact); only missing levels
     are created. Disk is done on the filesystem-discovery trigger
     PROTOTYPES, so every discovered drive/mount gets it.
  3. Dependencies Warning -> Critical -> Disaster, so a server at 96% CPU
     shows ONE Disaster problem, not three stacked problems.

Idempotent: managed triggers carry a threshold=<resource>:<level> tag and
are found by it on re-runs. Values/windows come from .env (THRESHOLD_CPU,
THRESHOLD_MEMORY, THRESHOLD_DISK, THRESHOLD_SUSTAIN, THRESHOLD_RECOVER);
re-running overwrites the global macros with them.

Run:  docker compose run --rm zabbix-automation python setup_thresholds.py [--dry-run]
"""

import os
import sys

from zbx_client import get_client, logger

DRY_RUN = '--dry-run' in sys.argv

LEVELS = [
    # (level, macro suffix, zabbix priority, label)
    ('warning', 'WARN', 3, 'Warning'),
    ('critical', 'CRIT', 4, 'Critical'),
    ('disaster', 'DISASTER', 5, 'Disaster'),
]


def _levels_from_env(name, default):
    raw = os.environ.get(name, '').strip() or default
    values = [v.strip().rstrip('%') for v in raw.split(',')]
    if len(values) != 3 or not all(v.replace('.', '', 1).isdigit() for v in values):
        raise SystemExit(f"{name} must be 3 comma-separated numbers (warning,critical,disaster), got '{raw}'")
    return values


THRESHOLDS = {
    'CPU': _levels_from_env('THRESHOLD_CPU', '80,90,95'),
    'MEMORY': _levels_from_env('THRESHOLD_MEMORY', '75,85,90'),
    'DISK': _levels_from_env('THRESHOLD_DISK', '85,90,95'),
}
SUSTAIN = os.environ.get('THRESHOLD_SUSTAIN', '').strip() or '30m'
RECOVER = os.environ.get('THRESHOLD_RECOVER', '').strip() or '10m'

GLOBAL_MACROS = {'{$THR.SUSTAIN}': SUSTAIN, '{$THR.RECOVER}': RECOVER}
for res, values in THRESHOLDS.items():
    for (_, suffix, _, _), value in zip(LEVELS, values):
        GLOBAL_MACROS[f'{{$THR.{res}.{suffix}}}'] = value

# Per template + resource: the item key, the name shown in the problem, and
# which already-existing trigger (by exact name) to adopt for each level.
TARGETS = [
    {
        'template': 'Windows by Zabbix agent', 'prefix': 'Windows', 'res': 'CPU',
        'prototype': False, 'key': 'system.cpu.util', 'subject': 'CPU utilization',
        'adopt': {
            'warning': 'Windows: CPU utilization is high (Average)',
            'critical': 'Windows: CPU utilization is high (High)',
            'disaster': 'Windows: CPU utilization is high (Disaster)',
        },
    },
    {
        'template': 'Windows by Zabbix agent', 'prefix': 'Windows', 'res': 'MEMORY',
        'prototype': False, 'key': 'vm.memory.util', 'subject': 'Memory utilization',
        'adopt': {
            'warning': 'Windows: Memory utilization is high (Average)',
            'critical': 'Windows: Memory utilization is high (High)',
            'disaster': 'Windows: Memory utilization is high (Disaster)',
        },
    },
    {
        'template': 'Windows by Zabbix agent', 'prefix': 'Windows', 'res': 'DISK',
        'prototype': True, 'key': 'vfs.fs.dependent.size[{#FSNAME},pused]',
        'subject': 'FS [{#FSLABEL}({#FSNAME})]: Space used',
        'adopt': {
            'warning': 'Windows: FS [{#FSLABEL}({#FSNAME})]: Space is low',
            'critical': 'Windows: FS [{#FSLABEL}({#FSNAME})]: Space is critically high',
            'disaster': 'Windows: FS [{#FSLABEL}({#FSNAME})]: Space is critically low',
        },
    },
    {
        'template': 'Linux by Zabbix agent', 'prefix': 'Linux', 'res': 'CPU',
        'prototype': False, 'key': 'system.cpu.util', 'subject': 'CPU utilization',
        'adopt': {'warning': 'Linux: High CPU utilization'},
    },
    {
        'template': 'Linux by Zabbix agent', 'prefix': 'Linux', 'res': 'MEMORY',
        'prototype': False, 'key': 'vm.memory.utilization', 'subject': 'Memory utilization',
        'adopt': {'warning': 'Linux: High memory utilization'},
    },
    {
        'template': 'Linux by Zabbix agent', 'prefix': 'Linux', 'res': 'DISK',
        'prototype': True, 'key': 'vfs.fs.dependent.size[{#FSNAME},pused]',
        'subject': 'FS [{#FSNAME}]: Space used',
        'adopt': {
            'warning': 'Linux: FS [{#FSNAME}]: Space is low',
            'critical': 'Linux: FS [{#FSNAME}]: Space is critically low',
        },
    },
]

TAG = 'threshold'


def sync_global_macros(client):
    existing = {m['macro']: m for m in client.call('usermacro.get', {
        'output': ['globalmacroid', 'macro', 'value'], 'globalmacro': True}) or []}
    for macro, value in GLOBAL_MACROS.items():
        cur = existing.get(macro)
        if cur and cur['value'] == value:
            continue
        was = f" (was {cur['value']})" if cur else ''
        logger.info(f"{'[DRY-RUN] ' if DRY_RUN else ''}Global macro {macro} = {value}{was}")
        if DRY_RUN:
            continue
        if cur:
            client.call('usermacro.updateglobal', {'globalmacroid': cur['globalmacroid'], 'value': value})
        else:
            client.call('usermacro.createglobal', {
                'macro': macro, 'value': value,
                'description': 'Server threshold -- managed by scripts/setup_thresholds.py'})


def desired_trigger(target, level, suffix, priority, label):
    tpl, key, res = target['template'], target['key'], target['res']
    thr = f'{{$THR.{res}.{suffix}}}'
    item = f'/{tpl}/{key}'
    return {
        'description': f"{target['prefix']}: {target['subject']} over {thr}% for {{$THR.SUSTAIN}} ({label})",
        'expression': f'min({item},{{$THR.SUSTAIN}})>={thr}',
        'recovery_mode': '1',
        'recovery_expression': f'max({item},{{$THR.RECOVER}})<{thr}',
        'priority': str(priority),
        'manual_close': '1',
        'status': '0',
        'opdata': 'Current: {ITEM.LASTVALUE1}',
        'comments': (f"{label} when every sample over the last {{$THR.SUSTAIN}} is >= {thr}%; "
                     f"resolves once it stays below for {{$THR.RECOVER}}. Thresholds are global "
                     f"macros (Administration > Macros), overridable per host. "
                     f"Managed by scripts/setup_thresholds.py."),
    }


def merge_tags(existing, res, level):
    tags = [{'tag': t['tag'], 'value': t['value']} for t in existing if t['tag'] != TAG]
    tags.append({'tag': TAG, 'value': f'{res.lower()}:{level}'})
    return tags


def sync_target(client, templateid, target):
    api = 'triggerprototype' if target['prototype'] else 'trigger'
    current = client.call(f'{api}.get', {
        'output': ['triggerid', 'description', 'expression', 'recovery_expression',
                   'priority', 'status', 'manual_close'],
        'templateids': [templateid], 'selectTags': ['tag', 'value'],
        'selectDependencies': ['triggerid'], 'inherited': False,
    }) or []
    by_tag = {t2['value']: t for t in current for t2 in t['tags'] if t2['tag'] == TAG}
    by_name = {t['description']: t for t in current}

    ids = {}
    for level, suffix, priority, label in LEVELS:
        want = desired_trigger(target, level, suffix, priority, label)
        tag_value = f"{target['res'].lower()}:{level}"
        have = by_tag.get(tag_value) or by_name.get(target['adopt'].get(level, '\0'))
        where = f"{target['template']} :: {want['description']}"

        if have:
            ids[level] = have['triggerid']
            # Always send the full definition -- cheap, exact, and it also
            # resets anything hand-edited in the UI back to the standard.
            logger.info(f"{'[DRY-RUN] ' if DRY_RUN else ''}UPDATE  {where}\n"
                        f"            was: [{have['priority']}] {have['description']} :: {have['expression']}")
            if not DRY_RUN:
                client.call(f'{api}.update', {'triggerid': have['triggerid'], **want,
                                              'tags': merge_tags(have['tags'], target['res'], level)})
        else:
            logger.info(f"{'[DRY-RUN] ' if DRY_RUN else ''}CREATE  {where}")
            if not DRY_RUN:
                res = client.call(f'{api}.create', {**want, 'tags': merge_tags([], target['res'], level)})
                ids[level] = res['triggerids'][0]

    # Warning depends on Critical, Critical on Disaster -- only the highest
    # breached level shows. Other (non-managed) dependencies are kept.
    if DRY_RUN:
        return
    managed = set(ids.values())
    deps_now = {t['triggerid']: [d['triggerid'] for d in t.get('dependencies', [])] for t in current}
    for lower, higher in (('warning', 'critical'), ('critical', 'disaster')):
        keep = [d for d in deps_now.get(ids[lower], []) if d not in managed]
        client.call(f'{api}.update', {'triggerid': ids[lower],
                                      'dependencies': [{'triggerid': d} for d in keep + [ids[higher]]]})
    keep = [d for d in deps_now.get(ids['disaster'], []) if d not in managed]
    client.call(f'{api}.update', {'triggerid': ids['disaster'],
                                  'dependencies': [{'triggerid': d} for d in keep]})


def main():
    client = get_client()
    logger.info(f"Thresholds: CPU={THRESHOLDS['CPU']} MEMORY={THRESHOLDS['MEMORY']} "
                f"DISK={THRESHOLDS['DISK']} sustain={SUSTAIN} recover={RECOVER}"
                f"{' [DRY-RUN]' if DRY_RUN else ''}")
    sync_global_macros(client)

    names = sorted({t['template'] for t in TARGETS})
    templates = {t['host']: t['templateid'] for t in client.call('template.get', {
        'output': ['templateid', 'host'], 'filter': {'host': names}}) or []}
    for target in TARGETS:
        tid = templates.get(target['template'])
        if not tid:
            logger.warning(f"Template '{target['template']}' not found -- skipping {target['res']}")
            continue
        sync_target(client, tid, target)

    logger.info("Server thresholds applied." if not DRY_RUN else "Dry run complete -- nothing changed.")


if __name__ == '__main__':
    main()
