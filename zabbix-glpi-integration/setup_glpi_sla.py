#!/usr/bin/env python3
"""
GLPI service levels for the NOC, from the customer SOW "Network SLA & Penalty"
table (incident response and resolution per severity):

    Severity   GLPI priority              Response (TTO)   Resolution (TTR)
    Sev 1      Very high, Major           15 min           2 h
    Sev 2      High                       15 min           3 h
    Sev 3      Medium, Low, Very low      15 min           4 h

Zabbix tickets get their priority from webhook_server.py's severity map
(Disaster -> Very high, High -> High, Average and below -> Medium or lower),
so a Zabbix "Disaster" lands on Sev 1 and a single link down (Average) on
Sev 3, matching the SOW's severity definitions.

Creates, if missing (never edits or deletes what already exists):
  - a 24x7 calendar (GLPI's Default calendar is Mon-Fri 08:00-20:00)
  - SLM "NOC Network SLA" on that calendar
  - one TTO and one TTR SLA per severity
  - one ticket business rule per severity that assigns both SLAs when a
    ticket is created, by priority

Only tickets created after this runs get SLAs: rules run on ticket creation,
and giving old tickets a 2-4 h deadline would mark them all overdue at once.

Idempotent: safe to re-run.
Run: docker exec glpi-webhook python /app/setup_glpi_sla.py
"""

import logging
import sys

import requests

from config import LOG_FORMAT
from glpi_client import GLPIClient

logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
logger = logging.getLogger('setup_glpi_sla')

CALENDAR_NAME = '24x7 (NOC)'
SLM_NAME = 'NOC Network SLA'

# GLPI SLA.type: 0 = time to resolve, 1 = time to own
TTR, TTO = 0, 1
# GLPI priority values: 1 Very low, 2 Low, 3 Medium, 4 High, 5 Very high, 6 Major
SEVERITIES = [
    # (label, priorities, response minutes, resolution hours)
    ('Sev 1', [5, 6], 15, 2),
    ('Sev 2', [4], 15, 3),
    ('Sev 3', [1, 2, 3], 15, 4),
]
PRIORITY_NAMES = {1: 'Very low', 2: 'Low', 3: 'Medium', 4: 'High', 5: 'Very high', 6: 'Major'}

RULE_ON_ADD = 1          # Rule "condition": run when a ticket is added
PATTERN_IS = 0           # RuleCriteria "condition": is


class Api:
    def __init__(self, glpi: GLPIClient):
        self.glpi = glpi

    def _url(self, itemtype):
        return f'{self.glpi.base_url}/{itemtype}'

    def find(self, itemtype, **fields):
        """First item of itemtype whose fields all equal the given values."""
        resp = requests.get(self._url(itemtype), headers=self.glpi._get_headers(),
                            params={'range': '0-999', 'is_deleted': 0}, timeout=30)
        if resp.status_code not in (200, 206):
            raise RuntimeError(f'GET {itemtype}: {resp.status_code} {resp.text[:200]}')
        for item in resp.json():
            if all(str(item.get(k)) == str(v) for k, v in fields.items()):
                return item
        return None

    def create(self, itemtype, data):
        resp = requests.post(self._url(itemtype), headers=self.glpi._get_headers(),
                             json={'input': data}, timeout=30)
        if resp.status_code != 201:
            raise RuntimeError(f'POST {itemtype}: {resp.status_code} {resp.text[:300]}')
        return resp.json()['id']

    def ensure(self, itemtype, match: dict, data: dict):
        existing = self.find(itemtype, **match)
        if existing:
            logger.info(f'  = {itemtype} exists: {match} (id={existing["id"]})')
            return existing['id']
        new_id = self.create(itemtype, {**match, **data})
        logger.info(f'  + {itemtype}: {match} (id={new_id})')
        return new_id


def setup(api: Api):
    logger.info('Calendar:')
    calendar_id = api.ensure('Calendar', {'name': CALENDAR_NAME},
                             {'entities_id': 0, 'is_recursive': 1,
                              'comment': 'Round-the-clock NOC service window (SOW: 24x7)'})
    for day in range(7):  # 0 = Sunday
        api.ensure('CalendarSegment', {'calendars_id': calendar_id, 'day': day},
                   {'begin': '00:00:00', 'end': '24:00:00', 'entities_id': 0, 'is_recursive': 1})

    logger.info('SLM:')
    slm_id = api.ensure('SLM', {'name': SLM_NAME},
                        {'calendars_id': calendar_id, 'entities_id': 0, 'is_recursive': 1,
                         'comment': 'Incident response and resolution SLAs from the customer network SOW'})

    logger.info('SLAs and rules:')
    for label, priorities, response_min, resolution_h in SEVERITIES:
        tto_id = api.ensure('SLA', {'name': f'{label} - Response {response_min} min'},
                            {'slms_id': slm_id, 'type': TTO, 'number_time': response_min,
                             'definition_time': 'minute', 'calendars_id': calendar_id,
                             'end_of_working_day': 0, 'entities_id': 0, 'is_recursive': 1})
        ttr_id = api.ensure('SLA', {'name': f'{label} - Resolution {resolution_h} h'},
                            {'slms_id': slm_id, 'type': TTR, 'number_time': resolution_h,
                             'definition_time': 'hour', 'calendars_id': calendar_id,
                             'end_of_working_day': 0, 'entities_id': 0, 'is_recursive': 1})

        names = ', '.join(PRIORITY_NAMES[p] for p in priorities)
        rule_name = f'SLA: {label} (priority {names})'
        # GLPI's API can't list the RuleTicket itemtype (search error 500);
        # the generic Rule itemtype lists it, filtered by sub_type
        if api.find('Rule', name=rule_name, sub_type='RuleTicket'):
            logger.info(f'  = rule exists: {rule_name}')
            continue
        rule_id = api.create('Rule', {
            'name': rule_name, 'sub_type': 'RuleTicket', 'match': 'OR', 'is_active': 1,
            'condition': RULE_ON_ADD, 'entities_id': 0, 'is_recursive': 1,
            'description': f'Assigns {label} response and resolution SLAs on ticket creation',
        })
        for p in priorities:
            api.create('RuleCriteria', {'rules_id': rule_id, 'criteria': 'priority',
                                        'condition': PATTERN_IS, 'pattern': str(p)})
        api.create('RuleAction', {'rules_id': rule_id, 'action_type': 'assign',
                                  'field': 'slas_id_tto', 'value': str(tto_id)})
        api.create('RuleAction', {'rules_id': rule_id, 'action_type': 'assign',
                                  'field': 'slas_id_ttr', 'value': str(ttr_id)})
        logger.info(f'  + rule: {rule_name} (id={rule_id})')


def main():
    with GLPIClient() as glpi:
        if not glpi.session_token and not glpi.init_session():
            logger.error('Could not open a GLPI API session')
            return 1
        setup(Api(glpi))
    logger.info('Done.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
