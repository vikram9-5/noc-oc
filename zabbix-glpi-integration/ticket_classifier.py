#!/usr/bin/env python3
"""
AI triage for human-raised GLPI tickets (email / helpdesk / phone -- not the
"[Zabbix] ..." tickets webhook_server.py creates, which are already
structured).

For each recent, open ticket that has no ITIL category yet, the local Ollama
model picks one of TRIAGE_CATEGORIES (created in GLPI if missing) and
suggests an urgency. The category is set on the ticket; the urgency is only
suggested in a private follow-up -- a person decides priority. A ticket that
already has a category (set by a person, or by an earlier run) is never
touched again.

Run via cron (host crontab):
    */10 * * * * docker exec glpi-webhook python /app/ticket_classifier.py >> /var/log/glpi-ticket-triage.log 2>&1
"""

import html
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import (
    LOG_LEVEL, LOG_FORMAT, OLLAMA_URL, LLM_MODEL, LLM_NUM_CTX,
    TRIAGE_ENABLED, TRIAGE_LOOKBACK_DAYS, TRIAGE_CATEGORIES,
)
from glpi_client import GLPIClient

logging.basicConfig(level=getattr(logging, LOG_LEVEL), format=LOG_FORMAT)
logger = logging.getLogger(__name__)

ZABBIX_TITLE_PREFIX = '[Zabbix]'
URGENCY_NAMES = {1: 'Very low', 2: 'Low', 3: 'Medium', 4: 'High', 5: 'Very high'}
SCAN_LIMIT = 300  # newest tickets looked at per run

SYSTEM_PROMPT = (
    "You triage IT helpdesk tickets. Pick the single best category from the list and an "
    "urgency from 1 (very low) to 5 (very high): 5 = business stopped for many users, "
    "4 = one critical system or a whole site affected, 3 = one user blocked, "
    "2 = inconvenience with a workaround, 1 = question or request. "
    'Reply with JSON only: {"category": "<exact name from the list>", "urgency": <1-5>, '
    '"reason": "<one short sentence>"}'
)


def _strip_html(text: str) -> str:
    # GLPI stores ticket content as HTML-escaped HTML.
    text = html.unescape(html.unescape(text or ''))
    text = re.sub(r'<[^>]+>', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def ensure_categories(glpi: GLPIClient) -> Dict[str, int]:
    resp = requests.get(f'{glpi.base_url}/ITILCategory', headers=glpi._get_headers(),
                        params={'range': '0-500'}, timeout=glpi._request_timeout)
    existing = {c['name']: c['id'] for c in (resp.json() if resp.status_code in (200, 206) else [])}
    for name in TRIAGE_CATEGORIES:
        if name in existing:
            continue
        r = requests.post(f'{glpi.base_url}/ITILCategory', headers=glpi._get_headers(),
                          json={'input': {'name': name, 'entities_id': 0, 'is_recursive': 1}},
                          timeout=glpi._request_timeout)
        if r.status_code == 201:
            existing[name] = r.json()['id']
            logger.info(f"Created GLPI ITIL category '{name}' (id={existing[name]})")
        else:
            logger.error(f"Could not create category '{name}': {r.status_code} {r.text[:200]}")
    return {n: existing[n] for n in TRIAGE_CATEGORIES if n in existing}


def candidate_tickets(glpi: GLPIClient) -> List[dict]:
    resp = requests.get(f'{glpi.base_url}/Ticket', headers=glpi._get_headers(),
                        params={'range': f'0-{SCAN_LIMIT - 1}', 'sort': 'id', 'order': 'DESC'},
                        timeout=glpi._request_timeout)
    tickets = resp.json() if resp.status_code in (200, 206) else []
    since = datetime.now() - timedelta(days=TRIAGE_LOOKBACK_DAYS)
    out = []
    for t in tickets:
        if (t.get('name') or '').startswith(ZABBIX_TITLE_PREFIX):
            continue
        if t.get('itilcategories_id') or t.get('status') in (5, 6) or t.get('is_deleted'):
            continue
        try:
            created = datetime.fromisoformat(str(t.get('date_creation')).replace(' ', 'T'))
        except ValueError:
            continue
        if created >= since:
            out.append(t)
    return out


def classify(ticket: dict, categories: List[str]) -> Optional[dict]:
    prompt = (
        f"Categories: {', '.join(categories)}\n\n"
        f"Ticket title: {ticket.get('name', '')}\n"
        f"Ticket description: {_strip_html(ticket.get('content', ''))[:1500]}"
    )
    resp = requests.post(f'{OLLAMA_URL}/api/chat', timeout=300, json={
        'model': LLM_MODEL,
        'messages': [{'role': 'system', 'content': SYSTEM_PROMPT}, {'role': 'user', 'content': prompt}],
        'stream': False,
        'format': 'json',
        'keep_alive': '30m',
        'options': {'temperature': 0, 'num_ctx': LLM_NUM_CTX, 'num_predict': 120},
    })
    resp.raise_for_status()
    try:
        result = json.loads(resp.json()['message']['content'])
        category = str(result.get('category', '')).strip()
        urgency = int(result.get('urgency', 3))
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    # The model sometimes changes case/spacing -- match loosely, fall back to Other.
    by_key = {c.lower().replace(' ', ''): c for c in categories}
    category = by_key.get(category.lower().replace(' ', ''), 'Other' if 'Other' in categories else None)
    if not category:
        return None
    return {'category': category, 'urgency': min(max(urgency, 1), 5),
            'reason': str(result.get('reason', '')).strip()[:300]}


def main():
    if not TRIAGE_ENABLED:
        logger.info("TRIAGE_ENABLED=false -- skipping")
        return

    with GLPIClient() as glpi:
        if not glpi.session_token:
            logger.error("Could not open a GLPI session")
            sys.exit(1)
        tickets = candidate_tickets(glpi)
        if not tickets:
            logger.info("No new uncategorized human-raised tickets")
            return
        category_ids = ensure_categories(glpi)
        if not category_ids:
            logger.error("No GLPI categories available -- skipping")
            sys.exit(1)

        for t in tickets:
            try:
                result = classify(t, list(category_ids))
            except requests.RequestException as e:
                logger.warning(f"Ticket #{t['id']}: LLM unavailable ({e}) -- will retry next run")
                return
            if not result:
                logger.warning(f"Ticket #{t['id']}: LLM gave no usable answer -- will retry next run")
                continue

            if not glpi.update_ticket(t['id'], itilcategories_id=category_ids[result['category']]):
                continue
            current = URGENCY_NAMES.get(t.get('urgency'), '?')
            suggested = URGENCY_NAMES[result['urgency']]
            note = (f"<p><b>AI triage</b> (local LLM): category set to <b>{html.escape(result['category'])}</b>. "
                    f"Suggested urgency: <b>{suggested}</b> (ticket currently: {current}) -- not changed, "
                    f"please review.</p><p>{html.escape(result['reason'])}</p>")
            glpi.add_followup(t['id'], note, is_private=True)
            logger.info(f"Ticket #{t['id']} -> {result['category']}, suggested urgency {result['urgency']} "
                        f"({t.get('name', '')[:60]})")


if __name__ == '__main__':
    main()
