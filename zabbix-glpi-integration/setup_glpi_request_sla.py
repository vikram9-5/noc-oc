#!/usr/bin/env python3
"""
GLPI SLAs for REQUEST tickets (type=2), by priority:

    GLPI priority      Tier          Response  Resolution  Clock           Target
    Very high, Major   Request P1    15 min    4 h         24x7            98%
    High               Request P2    30 min    8 h         Mon-Sat 9-21    95%
    Medium             Request P3    1 h       12 h        Mon-Sat 9-21    90%
    Low, Very low      Request P4    1 h       24 h        Mon-Sat 9-21    90%

Incident tickets keep the Sev 1-3 SLAs from setup_glpi_sla.py. Those rules
match on priority only, so these rules (created later = run later) match
type=Request AND priority and overwrite the SLA for requests.
Creates only what is missing. Idempotent.
Run: docker exec glpi-webhook python /app/setup_glpi_request_sla.py
"""
import logging, sys
from config import LOG_FORMAT
from glpi_client import GLPIClient
from setup_glpi_sla import Api, TTO, TTR, PRIORITY_NAMES, RULE_ON_ADD, PATTERN_IS, CALENDAR_NAME

logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
logger = logging.getLogger('setup_glpi_request_sla')

BH_CALENDAR = 'Mon-Sat 09-21 (NOC)'
SLM_NAME = 'NOC Request SLA'
TICKET_TYPE_REQUEST = 2
# (tier, priorities, response minutes, resolution hours, 24x7?)
TIERS = [
    ('Request P1', [5, 6], 15, 4, True),
    ('Request P2', [4], 30, 8, False),
    ('Request P3', [3], 60, 12, False),
    ('Request P4', [1, 2], 60, 24, False),
]


def setup(api: Api):
    cal_247 = api.ensure('Calendar', {'name': CALENDAR_NAME}, {'entities_id': 0, 'is_recursive': 1})
    for day in range(7):
        api.ensure('CalendarSegment', {'calendars_id': cal_247, 'day': day},
                   {'begin': '00:00:00', 'end': '24:00:00', 'entities_id': 0, 'is_recursive': 1})
    cal_bh = api.ensure('Calendar', {'name': BH_CALENDAR},
                        {'entities_id': 0, 'is_recursive': 1, 'comment': 'Request SLA hours: Mon-Sat 09:00-21:00'})
    for day in range(1, 7):  # 1 = Monday .. 6 = Saturday
        api.ensure('CalendarSegment', {'calendars_id': cal_bh, 'day': day},
                   {'begin': '09:00:00', 'end': '21:00:00', 'entities_id': 0, 'is_recursive': 1})

    slm_id = api.ensure('SLM', {'name': SLM_NAME},
                        {'calendars_id': cal_bh, 'entities_id': 0, 'is_recursive': 1,
                         'comment': 'Service request response/resolution SLAs'})

    for tier, prios, resp_min, res_h, is_247 in TIERS:
        cal = cal_247 if is_247 else cal_bh
        resp_label = f'{resp_min} min' if resp_min < 60 else f'{resp_min // 60} h'
        tto_id = api.ensure('SLA', {'name': f'{tier} - Response {resp_label}'},
                            {'slms_id': slm_id, 'type': TTO, 'number_time': resp_min,
                             'definition_time': 'minute', 'calendars_id': cal,
                             'end_of_working_day': 0, 'entities_id': 0, 'is_recursive': 1})
        ttr_id = api.ensure('SLA', {'name': f'{tier} - Resolution {res_h} h'},
                            {'slms_id': slm_id, 'type': TTR, 'number_time': res_h,
                             'definition_time': 'hour', 'calendars_id': cal,
                             'end_of_working_day': 0, 'entities_id': 0, 'is_recursive': 1})
        # AND rule (type + priority), so one rule per priority
        for p in prios:
            rule_name = f'SLA: {tier} (Request, priority {PRIORITY_NAMES[p]})'
            if api.find('Rule', name=rule_name, sub_type='RuleTicket'):
                logger.info(f'  = rule exists: {rule_name}')
                continue
            rid = api.create('Rule', {
                'name': rule_name, 'sub_type': 'RuleTicket', 'match': 'AND', 'is_active': 1,
                'condition': RULE_ON_ADD, 'entities_id': 0, 'is_recursive': 1,
                'description': f'Assigns {tier} SLAs to new Request tickets'})
            api.create('RuleCriteria', {'rules_id': rid, 'criteria': 'type',
                                        'condition': PATTERN_IS, 'pattern': str(TICKET_TYPE_REQUEST)})
            api.create('RuleCriteria', {'rules_id': rid, 'criteria': 'priority',
                                        'condition': PATTERN_IS, 'pattern': str(p)})
            api.create('RuleAction', {'rules_id': rid, 'action_type': 'assign',
                                      'field': 'slas_id_tto', 'value': str(tto_id)})
            api.create('RuleAction', {'rules_id': rid, 'action_type': 'assign',
                                      'field': 'slas_id_ttr', 'value': str(ttr_id)})
            logger.info(f'  + rule: {rule_name} (id={rid})')


def main():
    with GLPIClient() as glpi:
        if not glpi.session_token and not glpi.init_session():
            logger.error('Could not open a GLPI API session'); return 1
        setup(Api(glpi))
    logger.info('Done.'); return 0


if __name__ == '__main__':
    sys.exit(main())
