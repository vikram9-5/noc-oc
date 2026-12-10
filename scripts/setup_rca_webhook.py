#!/usr/bin/env python3
"""
Wires up Zabbix -> RCA service end-to-end via the API, so a manual
"Administration > Media Types > Import" step isn't required. Mirrors
setup_glpi_webhook.py's shape.

What it does (idempotent -- safe to re-run):
  1. Creates/updates an "RCA Analysis" webhook media type from
     rca-service/zabbix_mediatype_rca.js, with webhook_url pointing at the
     rca-service container (http://rca-service:5003/webhook) and the
     event/trigger/host macros it needs.
  2. Attaches that media type to ALERT_ZABBIX_USER (same user
     setup_alerting.py notifies -- default: Admin).
  3. Creates/updates ONE action, "RCA: analyze new problems", with only a
     "problem" operation (deliberately no recovery/update operations -- RCA
     only makes sense for new problems, not their resolution).

No-ops if RCA_ENABLED=false in .env (the RCA service uses the local ollama
container, so there is no API key to wait for).
"""

import os
from pathlib import Path

from zbx_client import get_client, logger

ALERT_ZABBIX_USER = os.environ.get('ALERT_ZABBIX_USER', 'Admin').strip()
RCA_ENABLED = os.environ.get('RCA_ENABLED', 'true').strip().lower() not in ('false', '0', 'no')

MEDIATYPE_NAME = 'RCA Analysis'
ACTION_NAME = 'RCA: analyze new problems'
WEBHOOK_URL = 'http://rca-service:5003/webhook'
# Zabbix severity: 0=Not classified, 1=Information, 2=Warning, 3=Average,
# 4=High, 5=Disaster. Only this and above trigger an RCA analysis --
# matches the GLPI ticket threshold so RCA text is available for the same
# problems that already page someone.
MIN_SEVERITY = os.environ.get('RCA_MIN_SEVERITY', '3').strip()

MACRO_PARAMS = {
    'event_id': '{EVENT.ID}',
    'event_severity': '{EVENT.SEVERITY}',
    'trigger_id': '{TRIGGER.ID}',
    'trigger_name': '{TRIGGER.NAME}',
    'host_id': '{HOST.ID}',
    'host_name': '{HOST.NAME}',
}

SCRIPT_PATH = Path('/app/zabbix_mediatype_rca.js')


def ensure_mediatype(client):
    script = SCRIPT_PATH.read_text()

    parameters = [{'name': 'webhook_url', 'value': WEBHOOK_URL}]
    parameters += [{'name': name, 'value': macro} for name, macro in MACRO_PARAMS.items()]

    payload = {
        'name': MEDIATYPE_NAME,
        'type': 4,  # WEBHOOK
        'script': script,
        'parameters': parameters,
        'process_tags': 1,
        'status': 0,  # enabled
        'message_templates': [
            {
                'eventsource': 0, 'recovery': 0,
                'subject': 'RCA requested: {EVENT.NAME}',
                'message': '{ALERT.MESSAGE}',
            },
        ],
    }

    existing = client.call('mediatype.get', {
        'output': ['mediatypeid'],
        'filter': {'name': [MEDIATYPE_NAME]},
    }) or []

    if existing:
        mediatypeid = existing[0]['mediatypeid']
        payload['mediatypeid'] = mediatypeid
        client.call('mediatype.update', payload)
        logger.info(f"Updated '{MEDIATYPE_NAME}' media type (id={mediatypeid})")
    else:
        result = client.call('mediatype.create', payload)
        mediatypeid = result['mediatypeids'][0]
        logger.info(f"Created '{MEDIATYPE_NAME}' media type (id={mediatypeid})")
    return mediatypeid


def ensure_user_media(client, userid, mediatypeid):
    user = client.call('user.get', {
        'output': ['userid'],
        'userids': [userid],
        # 'extend' (not just ['mediatypeid']) so any EXISTING media entries
        # keep their sendto/active/severity/period fields -- user.update
        # rejects an entry missing 'sendto', and a user can already have
        # other media types attached (e.g. GLPI) by the time this runs.
        'selectMedias': 'extend',
    })[0]
    existing_medias = user.get('medias', [])
    existing_ids = {m['mediatypeid'] for m in existing_medias}

    if mediatypeid in existing_ids:
        logger.info(f"User '{ALERT_ZABBIX_USER}' already has the RCA media type attached")
        return

    # user.update only accepts these fields per media entry -- 'extend' above
    # also returns read-only ones (mediaid, userdirectory_mediaid, etc.) that
    # must be stripped before passing existing entries back.
    _WRITABLE_MEDIA_FIELDS = ('mediatypeid', 'sendto', 'active', 'severity', 'period')
    sanitized_existing = [
        {k: m[k] for k in _WRITABLE_MEDIA_FIELDS if k in m} for m in existing_medias
    ]

    new_medias = sanitized_existing + [{
        'mediatypeid': mediatypeid,
        'sendto': 'rca-service',  # not used by webhook media types, but required
        'active': 0,  # enabled
        'severity': 63,  # all severities
        'period': '1-7,00:00-24:00',  # always
    }]
    client.call('user.update', {'userid': userid, 'medias': new_medias})
    logger.info(f"Attached '{MEDIATYPE_NAME}' media type to user '{ALERT_ZABBIX_USER}'")


def ensure_action(client, userid, mediatypeid):
    payload = {
        'name': ACTION_NAME,
        'eventsource': 0,  # trigger-based
        'status': 0,  # enabled
        'esc_period': '1h',
        'pause_suppressed': 1,  # don't bother analyzing problems during maintenance
        'notify_if_canceled': 0,
        'filter': {
            'evaltype': 0,
            'conditions': [
                {'conditiontype': 4, 'operator': 5, 'value': MIN_SEVERITY},
            ],
        },
        'operations': [{
            'operationtype': 0,  # send message
            'esc_step_from': 1,
            'esc_step_to': 1,
            'esc_period': '0',
            'opmessage': {'default_msg': 1, 'mediatypeid': mediatypeid},
            'opmessage_usr': [{'userid': userid}],
        }],
        # Deliberately no recovery_operations/update_operations: RCA only
        # runs once, on the new problem itself.
    }

    existing = client.call('action.get', {
        'output': ['actionid'],
        'filter': {'name': [ACTION_NAME]},
    }) or []

    if existing:
        actionid = existing[0]['actionid']
        payload['actionid'] = actionid
        client.call('action.update', payload)
        logger.info(f"Updated action '{ACTION_NAME}' (id={actionid})")
    else:
        result = client.call('action.create', payload)
        logger.info(f"Created action '{ACTION_NAME}' (id={result['actionids'][0]})")


def main():
    if not RCA_ENABLED:
        logger.info("RCA_ENABLED=false in .env -- skipping RCA webhook wiring.")
        return

    client = get_client()

    users = client.call('user.get', {
        'output': ['userid'],
        'filter': {'username': [ALERT_ZABBIX_USER]},
    }) or []
    if not users:
        logger.warning(f"Zabbix user '{ALERT_ZABBIX_USER}' not found -- skipping. "
                        f"Set ALERT_ZABBIX_USER in .env to an existing username.")
        return
    userid = users[0]['userid']

    mediatypeid = ensure_mediatype(client)
    ensure_user_media(client, userid, mediatypeid)
    ensure_action(client, userid, mediatypeid)

    logger.info("RCA webhook wiring complete. New problems (severity >= "
                f"{MIN_SEVERITY}) will now get an RCA message posted to their event -- "
                "check Monitoring > Problems > (click problem) > Messages in the Zabbix UI.")


if __name__ == '__main__':
    main()
