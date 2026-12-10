#!/usr/bin/env python3
"""
Nightly RAG indexer: fills the pgvector knowledge store (rag_store.py).

Sources
  zabbix_rca  One document per Zabbix problem that got an LLM RCA
              ("[RCA-Bot] ..." message, reused copies skipped). Holds the
              facts that matter for the next similar alert: host, host
              groups, trigger, severity, how it ended (resolved after N
              minutes / still open), the correlation script's "[RCA] Likely
              caused by ..." note, and the analysis text.
              Indexed once the problem is resolved, or after 3 days if it
              never resolves, so the outcome is known when it is stored.
  runbook     *.md / *.txt files in RAG_RUNBOOK_DIR (./rag-runbooks on the
              host), split into paragraph chunks. Edited files are
              re-embedded, deleted files are removed.
  host_inventory  One profile per Zabbix host (name, IPs/DNS, interfaces,
              host groups, templates, tags, inventory), split into chunks
              with LangChain's RecursiveCharacterTextSplitter. Every chunk
              starts with the host name and IPs, so any chunk alone says
              which host it is. metadata.ips is matched exactly by
              rag_store.search. Changed hosts are re-embedded, deleted hosts
              removed.
  sop         The customer portal's SOP library (PDFs, portal.db "sops"
              table, mounted read-only at /portal-data). Text per page via
              pypdf, chunked with the same LangChain splitter; every chunk
              names the SOP and page. Tenant-only SOPs carry that tenant's
              host group, so rag_store.search shows them only to that
              tenant. Deleted SOPs are removed.
  nvr_status  Current CCTV/NVR status (Zabbix API, "Hikvision NVR by ISAPI"
              items on hosts in the NVR group -- same rules as the portal's
              dashboard card): one document per NVR (uptime, cameras
              online/offline, recording/not recording, HDD, every camera),
              chunked with the LangChain splitter, each chunk headed by the
              NVR's name and summary; plus a fleet summary document. Carries
              the NVR's host groups for tenant scoping. Only changed chunks
              are re-embedded; NVRs that left the group are removed. Runs
              every 5 minutes on its own (--source nvr_status). The portal
              assistant uses these chunks to find WHICH NVR a question is
              about; the values it answers with are read live from Zabbix.

  incident_history  (2026-12-03) Every Zabbix problem of the last
              RAG_INDEX_DAYS days, not only the RCA'd ones, aggregated:
              one document per trigger (how many times, first/last time,
              typical and longest duration, open now, busiest hour, GLPI
              tickets, the last RCA root cause) and one summary per host (its
              most frequent problems). Answers "pehle bhi hua tha?", "kitni
              baar", "kab se". Only the counts change daily: those documents
              get their text updated without a new embedding.
  alert_kb    (2026-12-03) What an alert means: the description text the
              Zabbix templates ship with each trigger, one document per
              distinct description with up to 3 trigger names that use it.
              Shared by all tenants (generic template text).

SOPs are chunked by section and step (sop_chunker.py), not per page.

GLPI ticket numbers are attached from the glpi-webhook's "Ticket #N created"
ack (metadata.ticket_ids; reused-RCA occurrences add theirs to the
original's document), so /rag/search can find an incident by ticket number.
GLPI ticket text is not a source yet: every GLPI ticket solution today is the
integration's own "Issue Resolved Automatically" note, nothing a human wrote.

Run (cron, 03:15 daily -- after backup.sh at 02:00):
  docker exec rca-service python rag_indexer.py
  docker exec rca-service python rag_indexer.py --source nvr_status   (every 5 min)
Options: --limit N (index at most N new documents), --dry-run (count only),
--source NAME (only that source).
Only reads the zabbix DB / Zabbix API; writes only to the rag DB.
"""

import argparse
import fcntl
import hashlib
import logging
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

import db_context
import rag_store
import sop_chunker
import zabbix_client
from config import LOG_FORMAT, PORTAL_DB_PATH, PORTAL_SOP_DIR, RAG_INDEX_DAYS, RAG_RUNBOOK_DIR

logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
logger = logging.getLogger('rag_indexer')
# One line per embed batch otherwise (hundreds per run).
logging.getLogger('httpx').setLevel(logging.WARNING)

IST = timezone(timedelta(hours=5, minutes=30))
SEVERITY = ['Not classified', 'Information', 'Warning', 'Average', 'High', 'Disaster']
BATCH = 32
UNRESOLVED_AFTER_DAYS = 3
RUNBOOK_CHUNK_CHARS = 1200
HOST_CHUNK_CHARS = 800
HOST_CHUNK_OVERLAP = 80
NVR_GROUP = 'NVR'
NVR_CHUNK_CHARS = 900
NVR_CHUNK_OVERLAP = 0
# Healthy Hikvision HDD states, as in the template's HDD trigger
# (scripts/setup_nvr_isapi.py): idle/sleep is a spun-down disk, not a fault.
NVR_HDD_OK = {'ok', 'idle', 'sleep'}
SOURCES = rag_store.SOURCES
LOCK_FILE = '/tmp/rag_indexer.lock'

RCA_QUERY = """
SELECT a.eventid, a.clock AS ack_clock, a.message, e.clock AS ev_clock, e.objectid AS triggerid,
       e.name AS trigger_name, e.severity, r.clock AS r_clock,
       h.hostid, h.name AS host_name, i.name AS item_name,
       array(SELECT g.name FROM hosts_groups hg JOIN hstgrp g ON g.groupid = hg.groupid
             WHERE hg.hostid = h.hostid ORDER BY g.name) AS hostgroups
FROM acknowledges a
JOIN events e ON e.eventid = a.eventid AND e.source = 0 AND e.object = 0
LEFT JOIN event_recovery er ON er.eventid = e.eventid
LEFT JOIN events r ON r.eventid = er.r_eventid
JOIN LATERAL (SELECT f.itemid FROM functions f WHERE f.triggerid = e.objectid
              ORDER BY f.functionid LIMIT 1) f ON true
JOIN items i ON i.itemid = f.itemid
JOIN hosts h ON h.hostid = i.hostid
WHERE a.message LIKE '[RCA-Bot]%%' AND a.message NOT LIKE '[RCA-Bot] (reused%%'
  AND a.clock >= extract(epoch FROM now() - %s * interval '1 day')
  AND (r.clock IS NOT NULL OR a.clock < extract(epoch FROM now() - %s * interval '1 day'))
ORDER BY a.clock
"""

CORRELATION_QUERY = """
SELECT eventid, message FROM acknowledges
WHERE eventid = ANY(%s) AND message LIKE '[RCA] %%'
ORDER BY clock
"""

# Later occurrences of an indexed alert get "[RCA-Bot] (reused -- ... event
# <original>; ...)" instead of their own analysis, so they have no document of
# their own: their GLPI tickets are attached to the original's document.
REUSED_QUERY = """
SELECT eventid, (regexp_match(message, 'event ([0-9]+);'))[1]::bigint AS orig_eventid
FROM acknowledges
WHERE message LIKE '[RCA-Bot] (reused%%'
  AND clock >= extract(epoch FROM now() - %s * interval '1 day')
"""

# glpi-webhook acks every problem it opens a ticket for (AUTO_ACKNOWLEDGE_MESSAGE).
TICKET_QUERY = """
SELECT eventid, (regexp_match(message, 'Ticket #([0-9]+) created'))[1]::int AS ticket_id
FROM acknowledges
WHERE eventid = ANY(%s) AND message LIKE 'Automatically acknowledged by GLPI Integration%%'
ORDER BY clock
"""
MAX_TICKETS_IN_CONTENT = 10

# Hosts and discovered hosts (flags 0/4), monitored or disabled -- not templates.
HOSTS_QUERY = """
SELECT h.hostid, h.host, h.name, h.status, h.description,
       array(SELECT g.name FROM hosts_groups hg JOIN hstgrp g ON g.groupid = hg.groupid
             WHERE hg.hostid = h.hostid ORDER BY g.name) AS hostgroups,
       array(SELECT t.name FROM hosts_templates ht JOIN hosts t ON t.hostid = ht.templateid
             WHERE ht.hostid = h.hostid ORDER BY t.name) AS templates,
       array(SELECT ht.tag || CASE WHEN ht.value <> '' THEN ': ' || ht.value ELSE '' END
             FROM host_tag ht WHERE ht.hostid = h.hostid ORDER BY 1) AS tags
FROM hosts h
WHERE h.flags IN (0, 4) AND h.status IN (0, 1)
ORDER BY h.hostid
"""
INTERFACES_QUERY = """
SELECT hostid, type, main, useip, ip, dns, port FROM interface
WHERE hostid = ANY(%s) ORDER BY hostid, main DESC, type, interfaceid
"""
INTERFACE_TYPE = {1: 'Agent', 2: 'SNMP', 3: 'IPMI', 4: 'JMX'}


def _fmt_minutes(seconds: int) -> str:
    m = max(seconds // 60, 1)
    if m < 120:
        return f'{m} min'
    if m < 48 * 60:
        return f'{m // 60} h {m % 60} min'
    return f'{m // 1440} days'


def _hash(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


def _zabbix_rca_docs(existing: Dict[str, str]) -> List[Dict[str, Any]]:
    with db_context._connect() as conn, conn.cursor() as cur:
        cur.execute(RCA_QUERY, (RAG_INDEX_DAYS, UNRESOLVED_AFTER_DAYS))
        cols = [c[0] for c in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        # One event can carry two RCA-Bot messages (a retry): keep the newest.
        by_event = {str(r['eventid']): r for r in rows}
        cur.execute(CORRELATION_QUERY, ([int(e) for e in by_event],))
        correlations: Dict[str, List[str]] = {}
        for eventid, msg in cur.fetchall():
            correlations.setdefault(str(eventid), []).append(msg)
        cur.execute(REUSED_QUERY, (RAG_INDEX_DAYS,))
        reused_by: Dict[str, List[str]] = {}
        for eventid, orig in cur.fetchall():
            if orig and str(orig) in by_event:
                reused_by.setdefault(str(orig), []).append(str(eventid))
        all_events = list(by_event) + [e for es in reused_by.values() for e in es]
        cur.execute(TICKET_QUERY, ([int(e) for e in all_events],))
        ticket_of: Dict[str, int] = {}
        for eventid, ticket_id in cur.fetchall():
            if ticket_id:
                ticket_of.setdefault(str(eventid), ticket_id)

    docs = []
    for eventid, r in by_event.items():
        analysis = r['message'][len('[RCA-Bot] '):].strip()
        when = datetime.fromtimestamp(r['ev_clock'], tz=IST).strftime('%d-%b-%Y %H:%M IST')
        if r['r_clock']:
            outcome = f"resolved by itself or by the team after {_fmt_minutes(r['r_clock'] - r['ev_clock'])}"
        else:
            outcome = f"still open {UNRESOLVED_AFTER_DAYS}+ days later"
        corr = [re.sub(r'^\[RCA\]\s*', '', m).strip() for m in correlations.get(eventid, [])][:2]
        severity = SEVERITY[int(r['severity'])] if 0 <= int(r['severity']) < len(SEVERITY) else str(r['severity'])

        own_ticket = ticket_of.get(eventid)
        later_tickets = sorted({ticket_of[e] for e in reused_by.get(eventid, []) if e in ticket_of} - {own_ticket},
                               reverse=True)
        ticket_line = f"GLPI ticket: #{own_ticket}\n" if own_ticket else ''
        if later_tickets:
            shown = ', '.join(f'#{t}' for t in later_tickets[:MAX_TICKETS_IN_CONTENT])
            more = f' (+{len(later_tickets) - MAX_TICKETS_IN_CONTENT} more)' if len(later_tickets) > MAX_TICKETS_IN_CONTENT else ''
            ticket_line += f"Same alert again later (this analysis reused) on tickets: {shown}{more}\n"

        content = (f"{when} | {r['host_name']} | {r['trigger_name']} | severity {severity}\n"
                   + ticket_line
                   + f"Outcome: {outcome}\n"
                   + (f"Correlation: {'; '.join(corr)}\n" if corr else '')
                   + f"Analysis at the time: {analysis}")
        h = _hash(content)
        if existing.get(eventid) == h:
            continue
        groups = [g for g in (r['hostgroups'] or [])]
        docs.append({
            'source': 'zabbix_rca', 'source_id': eventid,
            'host_id': str(r['hostid']), 'host_name': r['host_name'], 'hostgroups': groups,
            'trigger_id': str(r['triggerid']), 'trigger_name': r['trigger_name'],
            'severity': int(r['severity']), 'occurred_at': int(r['ev_clock']),
            'content': content,
            'metadata': {'hash': h, 'item': r['item_name'], 'resolved': bool(r['r_clock']),
                         'duration_s': (r['r_clock'] - r['ev_clock']) if r['r_clock'] else None,
                         # Exact lookup by ticket number (rag_store.search): a
                         # vector search can't match "4245" reliably.
                         'ticket_id': own_ticket,
                         'ticket_ids': [str(t) for t in ([own_ticket] if own_ticket else []) + later_tickets]},
            # What gets embedded: the meaning of the problem, not dates/durations.
            'embed_text': (f"{r['trigger_name']} on {r['host_name']} ({', '.join(groups)}). "
                           f"Item: {r['item_name']}. {analysis}"),
        })
    return docs


def _chunk(text: str) -> List[str]:
    paras = [p.strip() for p in re.split(r'\n\s*\n', text) if p.strip()]
    chunks, cur = [], ''
    for p in paras:
        if cur and len(cur) + len(p) + 2 > RUNBOOK_CHUNK_CHARS:
            chunks.append(cur)
            cur = ''
        cur = f'{cur}\n\n{p}' if cur else p
        while len(cur) > RUNBOOK_CHUNK_CHARS:
            chunks.append(cur[:RUNBOOK_CHUNK_CHARS])
            cur = cur[RUNBOOK_CHUNK_CHARS:]
    if cur:
        chunks.append(cur)
    return chunks


def _runbook_docs(existing: Dict[str, str]) -> (List[Dict[str, Any]], List[str]):
    seen, docs = set(), []
    if os.path.isdir(RAG_RUNBOOK_DIR):
        for root, _, files in os.walk(RAG_RUNBOOK_DIR):
            for name in sorted(files):
                if not name.lower().endswith(('.md', '.txt')):
                    continue
                path = os.path.join(root, name)
                rel = os.path.relpath(path, RAG_RUNBOOK_DIR)
                if rel.lower() == 'readme.md':
                    continue
                with open(path, encoding='utf-8', errors='replace') as f:
                    text = f.read()
                title = os.path.splitext(name)[0].replace('_', ' ').replace('-', ' ')
                for n, chunk in enumerate(_chunk(text)):
                    sid = f'{rel}#{n}'
                    seen.add(sid)
                    content = f'Runbook "{title}" (part {n + 1}):\n{chunk}'
                    h = _hash(content)
                    if existing.get(sid) == h:
                        continue
                    docs.append({'source': 'runbook', 'source_id': sid, 'content': content,
                                 'metadata': {'hash': h, 'file': rel}, 'embed_text': f'{title}. {chunk}'})
    stale = [sid for sid in existing if sid not in seen]
    return docs, stale


def _host_docs(existing: Dict[str, str]) -> (List[Dict[str, Any]], List[str]):
    with db_context._connect() as conn, conn.cursor() as cur:
        cur.execute(HOSTS_QUERY)
        cols = [c[0] for c in cur.description]
        hosts = [dict(zip(cols, r)) for r in cur.fetchall()]
        ids = [h['hostid'] for h in hosts]
        cur.execute(INTERFACES_QUERY, (ids,))
        ifaces: Dict[int, List[tuple]] = {}
        for row in cur.fetchall():
            ifaces.setdefault(row[0], []).append(row[1:])
        cur.execute("SELECT * FROM host_inventory WHERE hostid = ANY(%s)", (ids,))
        inv_cols = [c[0] for c in cur.description]
        inventory = {r[0]: dict(zip(inv_cols, r)) for r in cur.fetchall()}

    splitter = RecursiveCharacterTextSplitter(chunk_size=HOST_CHUNK_CHARS, chunk_overlap=HOST_CHUNK_OVERLAP,
                                              separators=['\n\n', '\n', ', ', ' ', ''])
    seen, docs = set(), []
    for h in hosts:
        ips, dns, lines = [], [], []
        for itype, main, useip, ip, dnsname, port in ifaces.get(h['hostid'], []):
            if ip and ip not in ips:
                ips.append(ip)
            if dnsname and dnsname not in dns:
                dns.append(dnsname)
            addr = ip if useip else dnsname
            lines.append(f"- {INTERFACE_TYPE.get(itype, itype)} {addr}:{port}" + (' (main)' if main else ''))
        inv = [f"{k.replace('_', ' ')}: {v}" for k, v in (inventory.get(h['hostid']) or {}).items()
               if k not in ('hostid', 'inventory_mode') and isinstance(v, str) and v.strip()]
        sections = [
            f"Host: {h['name']} (technical name: {h['host']})\n"
            f"Status: {'monitored' if h['status'] == 0 else 'disabled'}\n"
            f"IP addresses: {', '.join(ips) or 'none'}"
            + (f"\nDNS names: {', '.join(dns)}" if dns else ''),
            'Interfaces:\n' + '\n'.join(lines) if lines else '',
            f"Host groups: {', '.join(h['hostgroups'] or [])}",
            f"Templates: {', '.join(h['templates'] or [])}" if h['templates'] else '',
            f"Tags: {', '.join(h['tags'] or [])}" if h['tags'] else '',
            'Inventory:\n' + '\n'.join(inv) if inv else '',
            f"Description: {h['description'].strip()}" if (h['description'] or '').strip() else '',
        ]
        chunks = splitter.split_text('\n\n'.join(s for s in sections if s))
        header = f"Host profile: {h['name']} | IP: {', '.join(ips) or 'none'}"
        for n, chunk in enumerate(chunks):
            sid = f"{h['hostid']}#{n}"
            seen.add(sid)
            part = f' (part {n + 1}/{len(chunks)})' if len(chunks) > 1 else ''
            content = f'{header}{part}\n{chunk}'
            hsh = _hash(content)
            if existing.get(sid) == hsh:
                continue
            docs.append({'source': 'host_inventory', 'source_id': sid,
                         'host_id': str(h['hostid']), 'host_name': h['name'],
                         'hostgroups': list(h['hostgroups'] or []), 'content': content,
                         'metadata': {'hash': hsh, 'host': h['host'], 'ips': ips, 'dns': dns,
                                      'part': n + 1, 'parts': len(chunks)},
                         'embed_text': content})
    stale = [sid for sid in existing if sid not in seen]
    return docs, stale


def _sop_docs(existing: Dict[str, str]) -> (List[Dict[str, Any]], List[str]):
    if not os.path.isfile(PORTAL_DB_PATH):
        # Mount missing: say so, and keep what is stored rather than delete it.
        logger.warning(f'Portal DB {PORTAL_DB_PATH} not found -- SOPs not indexed')
        return [], []
    conn = sqlite3.connect(f'file:{PORTAL_DB_PATH}?mode=ro', uri=True)
    try:
        rows = conn.execute("""
            SELECT s.id, s.title, s.category, s.filename, s.stored_name, s.tenant_id, t.zabbix_hostgroup
            FROM sops s LEFT JOIN tenants t ON t.id = s.tenant_id ORDER BY s.id
        """).fetchall()
    finally:
        conn.close()

    seen, docs = set(), []
    for sop_id, title, category, filename, stored, tenant_id, hostgroup in rows:
        try:
            pages = [(p.extract_text() or '') for p in PdfReader(os.path.join(PORTAL_SOP_DIR, stored)).pages]
        except Exception as e:
            # Unreadable this run: keep its stored chunks instead of dropping them.
            logger.warning(f'SOP {sop_id} ({filename}): cannot read PDF: {e}')
            seen.update(sid for sid in existing if sid.startswith(f'{sop_id}#'))
            continue
        chunks = sop_chunker.chunk_sop(title, pages)
        if not chunks:
            logger.warning(f'SOP {sop_id} ({filename}): no text in the PDF (scanned?) -- skipped')
            continue
        # Shared SOPs: no host group (search shows them to everyone). A tenant
        # with no host group still must not leak to others: give it a tag
        # that matches no real group.
        scope = [] if not tenant_id else [hostgroup or f'portal-tenant:{tenant_id}']
        for n, ch in enumerate(chunks):
            sid = f'{sop_id}#{n}'
            seen.add(sid)
            content = ch['text']
            h = _hash(content)
            if existing.get(sid) == h:
                continue
            docs.append({'source': 'sop', 'source_id': sid, 'hostgroups': scope, 'content': content,
                         'metadata': {'hash': h, 'sop_id': sop_id, 'title': title, 'category': category,
                                      'file': filename, 'page': ch['pages'][0] if ch['pages'] else None,
                                      'pages': ch['pages'], 'section': ch['section'],
                                      'section_title': ch['section_title'], 'steps': ch['steps'],
                                      'kind': ch['kind'], 'part': n, 'tenant_id': tenant_id},
                         'embed_text': ch['embed_text']})
    stale = [sid for sid in existing if sid not in seen]
    return docs, stale


def _nvr_rows() -> List[Dict[str, Any]]:
    """Per-NVR status from the Zabbix API, or None if the API is down (so
    the stored chunks are kept, not deleted). Mirrors the portal's
    services/zabbix.get_nvr_status()."""
    zbx = zabbix_client.get_client()
    groups = zbx.call('hostgroup.get', {'filter': {'name': [NVR_GROUP]}, 'output': ['groupid']})
    if groups is None:
        return None
    if not groups:
        return []
    hosts = zbx.call('host.get', {'output': ['hostid', 'host', 'name'], 'groupids': [groups[0]['groupid']],
                                  'filter': {'status': 0}, 'selectHostGroups': ['name'],
                                  'selectInterfaces': ['ip']})
    if hosts is None:
        return None
    items = zbx.call('item.get', {'output': ['hostid', 'name', 'key_', 'lastvalue', 'lastclock', 'state', 'error'],
                                  'hostids': [h['hostid'] for h in hosts], 'filter': {'status': 0}}) if hosts else []
    if items is None:
        return None
    by_host: Dict[str, Dict[str, dict]] = {}
    for i in items:
        if '{#' not in i['key_']:
            by_host.setdefault(i['hostid'], {})[i['key_']] = i

    def fresh(i):
        return bool(i) and i.get('lastclock', '0') != '0' and i.get('state') == '0'

    rows = []
    for h in hosts:
        d = by_host.get(h['hostid'], {})
        online = {k: i for k, i in d.items() if k.startswith('nvr.channel.online[') and fresh(i)}
        record = {k: i for k, i in d.items() if k.startswith('nvr.channel.record[') and fresh(i)}
        status_item, up, ping = d.get('nvr.isapi.status'), d.get('nvr.uptime'), d.get('icmpping')
        if fresh(status_item) or online:
            state = 'ok'
        else:
            err = (status_item or {}).get('error', '') or ''
            state = 'login failed' if ('401' in err or '403' in err) else (
                'port closed' if ping and ping.get('lastvalue') == '1' else 'unreachable')
        cams: Dict[str, dict] = {}
        for k, i in d.items():
            for prefix, field in (('nvr.channel.online[', 'online'), ('nvr.channel.record[', 'recording')):
                if not k.startswith(prefix):
                    continue
                ch = k[len(prefix):-1]
                cam = cams.setdefault(ch, {'channel': ch, 'name': None, 'online': None, 'recording': None})
                name = i.get('name', '')
                if cam['name'] is None and name.startswith('Camera [') and ']:' in name:
                    cam['name'] = name[len('Camera ['):name.rindex(']:')]
                if fresh(i):
                    cam[field] = i['lastvalue'] == '1'
        for c in cams.values():
            c['name'] = c['name'] or f"Channel {c['channel']}"
        rows.append({
            'hostid': h['hostid'], 'name': h['name'], 'host': h['host'], 'state': state,
            'hostgroups': [g['name'] for g in h.get('hostgroups', [])],
            'ips': list(dict.fromkeys(i['ip'] for i in h.get('interfaces', []) if i.get('ip'))),
            'uptime': int(float(up['lastvalue'])) if fresh(up) and up['lastvalue'] else None,
            'hdd': [(k[len('nvr.hdd.status['):-1], i['lastvalue']) for k, i in sorted(d.items())
                    if k.startswith('nvr.hdd.status[') and fresh(i)],
            'cameras': sorted(cams.values(), key=lambda c: int(c['channel']) if c['channel'].isdigit() else 0),
        })
    return rows


def _fmt_uptime(sec) -> str:
    if sec is None:
        return 'unknown'
    d, h = sec // 86400, (sec % 86400) // 3600
    return f'{d} days {h} h' if d else f'{h} h {(sec % 3600) // 60} min'


def _nvr_summary(r: Dict[str, Any]) -> Dict[str, Any]:
    cams = r['cameras']
    off = [c for c in cams if c.get('online') is False]
    norec = [c for c in cams if c.get('recording') is False]
    bad_hdd = [f'{n} {v}' for n, v in r['hdd'] if v.lower() not in NVR_HDD_OK]
    # Channel dropped out of the NVR's channel list (items unsupported): unknown, not fine
    nodata = [c for c in cams if c.get('online') is None]
    if r['state'] != 'ok':
        overall = f"NO DATA ({r['state']})"
    elif off or norec or bad_hdd or nodata:
        overall = 'NEEDS ATTENTION'
    else:
        overall = 'HEALTHY'
    return {'off': off, 'norec': norec, 'bad_hdd': bad_hdd, 'nodata': nodata, 'overall': overall,
            'online': sum(1 for c in cams if c.get('online')),
            'recording': sum(1 for c in cams if c.get('recording'))}


def _nvr_docs(existing: Dict[str, str]) -> (List[Dict[str, Any]], List[str]):
    rows = _nvr_rows()
    if rows is None:
        logger.warning('Zabbix API unavailable -- NVR status not indexed, stored chunks kept')
        return [], []
    splitter = RecursiveCharacterTextSplitter(chunk_size=NVR_CHUNK_CHARS, chunk_overlap=NVR_CHUNK_OVERLAP,
                                              separators=['\n\n', '\n', ' ', ''])
    seen, docs = set(), []

    def add(sid, host_id, host_name, hostgroups, header, body, meta):
        chunks = splitter.split_text(body) or ['']
        for n, chunk in enumerate(chunks):
            cid = f'{sid}#{n}'
            seen.add(cid)
            part = f' (part {n + 1}/{len(chunks)})' if len(chunks) > 1 else ''
            content = f'{header}{part}\n{chunk}'.rstrip()
            hsh = _hash(content)
            if existing.get(cid) == hsh:
                continue
            docs.append({'source': 'nvr_status', 'source_id': cid, 'host_id': host_id, 'host_name': host_name,
                         'hostgroups': hostgroups, 'content': content,
                         'metadata': dict(meta, hash=hsh, part=n + 1, parts=len(chunks)),
                         'embed_text': content})

    fleet_bad, fleet_nodata, fleet_off, fleet_norec, fleet_hdd = [], [], [], [], []
    for r in rows:
        s = _nvr_summary(r)
        n_cam = len(r['cameras'])
        if r['state'] != 'ok':
            fleet_nodata.append(f"{r['name']} ({r['state']})")
            header = f"CCTV NVR status: {r['name']} | {s['overall']}"
            # Plain on purpose: naming HDD/recording here made these chunks the
            # top hits for "HDD problem" / "not recording" questions.
            body = f"{r['name']} is not reachable by the monitoring ({r['state']}).\nIP: {', '.join(r['ips']) or 'none'}"
        else:
            if s['overall'] != 'HEALTHY':
                fleet_bad.append(r['name'])
            # Grouped per NVR: a flat "NVR ch N name" list got NVRs and
            # channels mixed up by the small assistant model.
            if s['off']:
                fleet_off.append((r['name'], [f"ch {c['channel']} {c['name']}" for c in s['off']]))
            if s['norec']:
                fleet_norec.append((r['name'], [f"ch {c['channel']} {c['name']}" for c in s['norec']]))
            if s['bad_hdd']:
                fleet_hdd.append(f"{r['name']}: {', '.join(s['bad_hdd'])}")
            hdd = ', '.join(f"{n} {'OK' if v == 'ok' else v}" for n, v in r['hdd']) or 'no data'
            header = (f"CCTV NVR status: {r['name']} | {s['overall']} | cameras online {s['online']}/{n_cam}, "
                      f"recording {s['recording']}/{n_cam}, HDD {hdd}")
            lines = [
                f"NVR: {r['name']} (IP {', '.join(r['ips']) or 'none'})",
                f"Uptime: {_fmt_uptime(r['uptime'])}",
                f"Cameras: {n_cam} total, {s['online']} online, {len(s['off'])} offline",
                f"Recording: {s['recording']} recording, {len(s['norec'])} not recording",
                f"HDD: {hdd}",
                'Offline cameras: ' + (', '.join(f"ch {c['channel']} {c['name']}" for c in s['off']) or 'none'),
                'Not recording cameras: ' + (', '.join(f"ch {c['channel']} {c['name']}" for c in s['norec']) or 'none'),
                'No data cameras (missing from the NVR channel list): '
                + (', '.join(f"ch {c['channel']} {c['name']}" for c in s['nodata']) or 'none'),
                '',
                'Camera list:',
            ] + [f"- ch {c['channel']} {c['name']}: "
                 f"{'online' if c.get('online') else 'offline' if c.get('online') is False else 'no data'}, "
                 f"{'recording' if c.get('recording') else 'not recording' if c.get('recording') is False else 'no data'}"
                 for c in r['cameras']]
            body = '\n'.join(lines)
        add(r['hostid'], r['hostid'], r['name'], r['hostgroups'], header, body,
            {'host': r['host'], 'ips': r['ips'], 'state': r['state'], 'overall': s['overall']})

    if rows:
        # One fleet document per topic, so "which cameras are offline" or
        # "HDD problems" retrieves the whole answer in one place.
        ok = len(rows) - len(fleet_nodata)
        totals = (f"{len(rows)} NVRs, {ok - len(fleet_bad)} healthy, {len(fleet_bad)} need attention, "
                  f"{len(fleet_nodata)} no data")
        fleet = [
            ('summary', f'CCTV NVR fleet summary: {totals}',
             'NVRs needing attention: ' + (', '.join(fleet_bad) or 'none')),
            ('offline', f'CCTV NVR fleet: offline cameras, {sum(len(c) for _, c in fleet_off)} cameras '
                        f'on {len(fleet_off)} NVRs',
             '\n'.join(f'- {n} ({len(c)} offline): {", ".join(c)}' for n, c in fleet_off)
             or 'No camera is offline.'),
            ('recording', f'CCTV NVR fleet: cameras not recording, {sum(len(c) for _, c in fleet_norec)} cameras '
                          f'on {len(fleet_norec)} NVRs',
             '\n'.join(f'- {n} ({len(c)} not recording): {", ".join(c)}' for n, c in fleet_norec)
             or 'Every camera is recording.'),
            ('hdd', f'CCTV NVR fleet: HDD / hard disk problems on {len(fleet_hdd)} NVRs',
             '\n'.join(f'- {x}' for x in fleet_hdd) or f'All HDDs OK on the {ok} reachable NVRs.'),
            ('nodata', f'CCTV NVR fleet: NVRs not reachable / no data, {len(fleet_nodata)} in total',
             '\n'.join(f'- {x}' for x in fleet_nodata) or 'All NVRs are reachable.'),
        ]
        for topic, header, body in fleet:
            add(f'fleet-{topic}', None, None, [NVR_GROUP], header, body, {'fleet': topic})
    stale = [sid for sid in existing if sid not in seen]
    return docs, stale


INCIDENT_QUERY = """
WITH p AS (
    SELECT e.eventid, e.objectid, e.clock, e.severity, e.name, r.clock AS rclock
    FROM events e
    LEFT JOIN event_recovery er ON er.eventid = e.eventid
    LEFT JOIN events r ON r.eventid = er.r_eventid
    WHERE e.source = 0 AND e.object = 0 AND e.value = 1
      AND e.clock >= extract(epoch FROM now() - %(days)s * interval '1 day')
)
SELECT p.objectid AS triggerid, count(*) AS n, min(p.clock) AS first, max(p.clock) AS last,
       max(p.severity) AS severity,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY p.rclock - p.clock)
           FILTER (WHERE p.rclock IS NOT NULL) AS median_s,
       max(p.rclock - p.clock) AS longest_s,
       count(*) FILTER (WHERE p.rclock IS NULL) AS open_n,
       (array_agg(p.name ORDER BY p.clock DESC))[1] AS name,
       (array_agg(p.rclock ORDER BY p.clock DESC))[1] AS last_rclock,
       mode() WITHIN GROUP (ORDER BY ((p.clock + 19800) / 3600) %% 24) AS busy_hour
FROM p GROUP BY p.objectid
"""
INCIDENT_HOST_QUERY = """
SELECT DISTINCT ON (f.triggerid) f.triggerid, h.hostid, h.name AS host_name, i.name AS item_name,
       array(SELECT g.name FROM hosts_groups hg JOIN hstgrp g ON g.groupid = hg.groupid
             WHERE hg.hostid = h.hostid ORDER BY g.name) AS hostgroups,
       t.comments
FROM functions f JOIN items i ON i.itemid = f.itemid JOIN hosts h ON h.hostid = i.hostid
JOIN triggers t ON t.triggerid = f.triggerid
WHERE f.triggerid = ANY(%s)
ORDER BY f.triggerid, f.functionid
"""
# Distinct tickets: one event can carry the integration's ack more than once.
INCIDENT_TICKET_QUERY = """
SELECT objectid, count(*) AS n, (array_agg(ticket ORDER BY last DESC))[1:5] AS latest
FROM (
    SELECT e.objectid, (regexp_match(a.message, 'Ticket #([0-9]+) created'))[1] AS ticket, max(a.clock) AS last
    FROM acknowledges a JOIN events e ON e.eventid = a.eventid
    WHERE a.message LIKE 'Automatically acknowledged by GLPI Integration%%'
      AND a.clock >= extract(epoch FROM now() - %s * interval '1 day')
    GROUP BY 1, 2
) t WHERE ticket IS NOT NULL
GROUP BY objectid
"""
# Plain-text global macros ({$THR.CPU.CRIT} -> 90) for the alert descriptions.
# type 0 only: secret (1) and vault (2) macros are never read.
GLOBAL_MACRO_QUERY = "SELECT macro, value FROM globalmacro WHERE type = 0"


def _global_macros() -> Dict[str, str]:
    with db_context._connect() as conn, conn.cursor() as cur:
        cur.execute(GLOBAL_MACRO_QUERY)
        return {m: v for m, v in cur.fetchall() if v is not None and len(v) <= 40}


def _alert_text(comments: str, macros: Dict[str, str]) -> str:
    """Template description made readable: macros resolved, our own
    bookkeeping sentences ("Managed by scripts/...") dropped."""
    text = re.sub(r'\r\n?', '\n', comments or '').strip()
    text = re.sub(r'\{\$[A-Z0-9_.]+(?::[^}]*)?\}', lambda m: macros.get(m.group(0), m.group(0)), text)
    text = re.sub(r'Thresholds are global macros[^\n]*', '', text)
    text = re.sub(r'Managed by scripts/\S+', '', text)
    return re.sub(r'[ \t]+', ' ', re.sub(r'\n{3,}', '\n\n', text)).strip()
HOST_SUMMARY_TOP = 10


def _ist(clock: int, fmt: str = '%d-%b-%Y %H:%M IST') -> str:
    return datetime.fromtimestamp(int(clock), tz=IST).strftime(fmt)


def _last_root_causes() -> Dict[str, str]:
    """trigger id -> "Root cause: ..." line of its newest stored RCA."""
    out: Dict[str, str] = {}
    with rag_store.connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT DISTINCT ON (trigger_id) trigger_id, content FROM rag_documents
                       WHERE source = 'zabbix_rca' ORDER BY trigger_id, occurred_at DESC""")
        for tid, content in cur.fetchall():
            m = re.search(r'Root cause:\s*(.+)', content)
            if m:
                out[tid] = m.group(1).strip()[:300]
    return out


def _incident_docs(existing: Dict[str, str]) -> (List[Dict[str, Any]], List[str]):
    with db_context._connect() as conn, conn.cursor() as cur:
        cur.execute(INCIDENT_QUERY, {'days': RAG_INDEX_DAYS})
        cols = [c[0] for c in cur.description]
        stats = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
        cur.execute(INCIDENT_HOST_QUERY, (list(stats),))
        hcols = [c[0] for c in cur.description]
        hinfo = {r[0]: dict(zip(hcols, r)) for r in cur.fetchall()}
        cur.execute(INCIDENT_TICKET_QUERY, (RAG_INDEX_DAYS,))
        tickets = {r[0]: (r[1], [t for t in (r[2] or []) if t]) for r in cur.fetchall()}
    causes = _last_root_causes()
    macros = _global_macros()

    seen, docs = set(), []
    per_host: Dict[int, List[Dict[str, Any]]] = {}
    for tid, st in stats.items():
        h = hinfo.get(tid)
        if not h:
            continue   # trigger deleted since
        sev = SEVERITY[int(st['severity'])] if 0 <= int(st['severity']) < len(SEVERITY) else str(st['severity'])
        n, open_n = int(st['n']), int(st['open_n'])
        dur = []
        if st['median_s'] is not None:
            dur.append(f"usually lasts {_fmt_minutes(int(st['median_s']))} (median)")
        if st['longest_s'] is not None:
            dur.append(f"longest {_fmt_minutes(int(st['longest_s']))}")
        tn, tlatest = tickets.get(tid, (0, []))
        last_state = 'still open now' if st['last_rclock'] is None else \
            f"resolved after {_fmt_minutes(int(st['last_rclock']) - int(st['last']))}"
        lines = [
            f"Incident history: {h['host_name']} | {st['name']}",
            f"Last {RAG_INDEX_DAYS} days: happened {n} time{'s' if n != 1 else ''} "
            f"(first {_ist(st['first'], '%d-%b-%Y')}, last {_ist(st['last'])}, {last_state}). "
            f"Highest severity: {sev}.",
        ]
        if dur:
            lines.append('Duration: ' + ', '.join(dur) + '.')
        if n >= 5:
            lines.append(f"Most often around {int(st['busy_hour']):02d}:00 IST.")
        if open_n:
            lines.append(f"Open right now: {open_n}.")
        if tn:
            lines.append(f"GLPI tickets: {tn}" + (f" (latest {', '.join('#' + t for t in tlatest)})" if tlatest else '') + '.')
        if causes.get(str(tid)):
            lines.append(f"Last RCA root cause: {causes[str(tid)]}")
        meaning = _alert_text(h['comments'], macros)
        if meaning:
            lines.append(f"What the alert means: {meaning[:300]}")
        content = '\n'.join(lines)
        sid = f't:{tid}'
        seen.add(sid)
        per_host.setdefault(h['hostid'], []).append({'name': st['name'], 'n': n, 'last': st['last'],
                                                     'open': open_n, 'h': h})
        groups = list(h['hostgroups'] or [])
        embed_text = (f"Incident history, past occurrences and how often it happened before: "
                      f"{st['name']} on {h['host_name']} ({', '.join(groups)}). Item: {h['item_name']}. "
                      + (f"Root cause seen: {causes[str(tid)]}" if causes.get(str(tid)) else ''))
        hsh = _hash(content)
        if existing.get(sid) == hsh:
            continue
        docs.append({'source': 'incident_history', 'source_id': sid, 'host_id': str(h['hostid']),
                     'host_name': h['host_name'], 'hostgroups': groups, 'trigger_id': str(tid),
                     'trigger_name': st['name'], 'severity': int(st['severity']), 'occurred_at': int(st['last']),
                     'content': content, 'embed_text': embed_text,
                     'metadata': {'hash': hsh, 'count': n, 'open': open_n, 'kind': 'trigger',
                                  'ticket_ids': tlatest}})

    for hostid, items in per_host.items():
        h = items[0]['h']
        items.sort(key=lambda x: -x['n'])
        total = sum(x['n'] for x in items)
        top = items[:HOST_SUMMARY_TOP]
        lines = [f"Incident history summary: {h['host_name']}",
                 f"Last {RAG_INDEX_DAYS} days: {len(items)} different problem{'s' if len(items) != 1 else ''}, "
                 f"{total} occurrence{'s' if total != 1 else ''} in total. Most frequent:"]
        lines += [f"- {x['name']}: {x['n']}x, last {_ist(x['last'], '%d-%b-%Y')}"
                  + (' (open now)' if x['open'] else '') for x in top]
        if len(items) > len(top):
            lines.append(f"... and {len(items) - len(top)} more")
        content = '\n'.join(lines)
        sid = f'h:{hostid}'
        seen.add(sid)
        groups = list(h['hostgroups'] or [])
        embed_text = (f"Problem history summary of host {h['host_name']} ({', '.join(groups)}): which "
                      f"problems and alerts happened on it before, most frequent issues: "
                      + '; '.join(x['name'] for x in top))
        hsh = _hash(content)
        if existing.get(sid) == hsh:
            continue
        docs.append({'source': 'incident_history', 'source_id': sid, 'host_id': str(hostid),
                     'host_name': h['host_name'], 'hostgroups': groups, 'content': content,
                     'embed_text': embed_text, 'occurred_at': int(max(x['last'] for x in items)),
                     'metadata': {'hash': hsh, 'count': total, 'kind': 'host'}})
    stale = [sid for sid in existing if sid not in seen]
    return docs, stale


ALERT_KB_QUERY = """
SELECT t.comments, array_agg(DISTINCT t.description) AS names, count(DISTINCT h.hostid) AS hosts
FROM triggers t
JOIN functions f ON f.triggerid = t.triggerid
JOIN items i ON i.itemid = f.itemid
JOIN hosts h ON h.hostid = i.hostid
WHERE t.flags IN (0, 4) AND h.status = 0 AND h.flags IN (0, 4) AND btrim(t.comments) <> ''
GROUP BY t.comments
"""


def _alert_kb_docs(existing: Dict[str, str]) -> (List[Dict[str, Any]], List[str]):
    with db_context._connect() as conn, conn.cursor() as cur:
        cur.execute(ALERT_KB_QUERY)
        rows = cur.fetchall()
    macros = _global_macros()
    # Per-instance copies of one template text (one per NIC / disk / port)
    # differ only in the instance name: merge them into one document.
    merged: Dict[str, list] = {}
    for comments, names, nhosts in rows:
        text = _alert_text(comments, macros)
        if len(text) < 15:
            continue
        key = re.sub(r'\{\$[^}]*\}|"[^"\n]*"|\[[^\]\n]*\]', '_', text)
        m = merged.setdefault(key, [text, [], 0])
        m[1] += names
        m[2] = max(m[2], nhosts)
    seen, docs = set(), []
    for text, names, nhosts in merged.values():
        names = list(dict.fromkeys(names))
        # Interface/disk instance names differ per trigger: show a few.
        names = sorted(names, key=len)[:3]
        sid = _hash(text)[:16]
        seen.add(sid)
        content = (f"Alert reference: {names[0]}\n"
                   + (f"Also named: {'; '.join(names[1:])}\n" if len(names) > 1 else '')
                   + f"What it means: {text[:900]}\n"
                   + f"Monitored on {nhosts} host{'s' if nhosts != 1 else ''}.")
        hsh = _hash(content)
        if existing.get(sid) == hsh:
            continue
        docs.append({'source': 'alert_kb', 'source_id': sid, 'hostgroups': [], 'content': content,
                     'trigger_name': names[0],
                     'embed_text': f"What does the alert mean, why it fires: {'; '.join(names)}. {text[:900]}",
                     'metadata': {'hash': hsh, 'names': names}})
    stale = [sid for sid in existing if sid not in seen]
    return docs, stale


def _embed_and_store(docs: List[Dict[str, Any]], label: str) -> int:
    done = 0
    started = time.time()
    if docs:
        # Same embedded text as stored (e.g. only a count or date changed):
        # update the shown text, keep the stored vector.
        old = rag_store.existing_embed_hashes(docs[0]['source'])
        for d in docs:
            # Model in the hash: a model switch re-embeds everything
            d.setdefault('metadata', {})['ehash'] = _hash(rag_store.RAG_EMBED_MODEL + '\n' + d['embed_text'])
        same = [d for d in docs if old.get(d['source_id']) == d['metadata']['ehash']]
        if same:
            rag_store.update_text(same)
            logger.info(f'{label}: {len(same)} updated without re-embedding')
        same_ids = {d['source_id'] for d in same}
        docs = [d for d in docs if d['source_id'] not in same_ids]
    for i in range(0, len(docs), BATCH):
        batch = docs[i:i + BATCH]
        vectors = rag_store.embed_documents([d['embed_text'] for d in batch])
        rag_store.upsert(batch, vectors)
        done += len(batch)
        if done % (BATCH * 16) == 0 or done == len(docs):
            rate = done / max(time.time() - started, 0.001)
            logger.info(f'{label}: {done}/{len(docs)} embedded ({rate:.1f} docs/s)')
    return done


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--limit', type=int, default=0, help='index at most N new documents per source')
    ap.add_argument('--dry-run', action='store_true', help='count what would be indexed, write nothing')
    ap.add_argument('--source', choices=SOURCES, help='index only this source')
    args = ap.parse_args()

    lock = open(LOCK_FILE, 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logger.warning('Another indexer run is still going -- exiting')
        return 0

    t0 = time.time()
    builders = {
        'zabbix_rca': lambda e: (_zabbix_rca_docs(e), []),
        'runbook': _runbook_docs,
        'host_inventory': _host_docs,
        'sop': _sop_docs,
        'nvr_status': _nvr_docs,
        'incident_history': _incident_docs,
        'alert_kb': _alert_kb_docs,
    }
    todo = [args.source] if args.source else list(SOURCES)
    work = {}
    for src in todo:
        docs, stale = builders[src](rag_store.existing_source_ids(src))
        work[src] = (docs[:args.limit] if args.limit else docs, stale)
    logger.info('To index: ' + ', '.join(f'{src} {len(d)} new/changed, {len(st)} stale'
                                         for src, (d, st) in work.items()))
    if args.dry_run:
        return 0

    removed = 0
    for src, (docs, stale) in work.items():
        _embed_and_store(docs, src)
        if src != 'zabbix_rca':
            removed += rag_store.delete(src, stale)
    logger.info(f'Done in {time.time() - t0:.0f}s (removed {removed}). Store now: {rag_store.stats()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
