#!/usr/bin/env python3
"""
Wires up Zabbix -> GLPI ticket creation end-to-end via the API, so the
manual "Administration > Media Types > Import" step documented in
README.md Step 5C isn't required.

What it does (idempotent -- safe to re-run):
  1. Creates/updates a "GLPI Integration" webhook media type from
     zabbix-glpi-integration/zabbix_mediatype_glpi.js, with webhook_url
     pointing at the glpi-webhook container (http://glpi-webhook:5002/webhook)
     and every other parameter mapped to the matching Zabbix macro.
  2. Attaches that media type to ALERT_ZABBIX_USER (same user
     scripts/setup_alerting.py notifies -- default: Admin).
  3. Creates/updates ONE action, "GLPI: create/update/close tickets", that
     fires on Average/Medium severity and above (Not classified/Information/
     Warning stay Zabbix-only -- see MIN_SEVERITY below) and sends to that
     media type -- covers ticket creation, auto-close on recovery, and
     update/ack followups (the JS script derives which from event/recovery/
     update status, see its own header comment).

Requires GLPI_APP_TOKEN/GLPI_USER_TOKEN to already be set in .env (run
./setup_glpi_api.sh first) -- glpi-webhook can't authenticate to GLPI
without them, so there's no point wiring Zabbix up to call it yet.
"""

import os
import sys
from pathlib import Path
from zbx_client import get_client, logger

ALERT_ZABBIX_USER = os.environ.get('ALERT_ZABBIX_USER', 'Admin').strip()
GLPI_APP_TOKEN = os.environ.get('GLPI_APP_TOKEN', '').strip()
GLPI_USER_TOKEN = os.environ.get('GLPI_USER_TOKEN', '').strip()

MEDIATYPE_NAME = 'GLPI Integration'
ACTION_NAME = 'GLPI: create/update/close tickets'
WEBHOOK_URL = 'http://glpi-webhook:5002/webhook'
# Zabbix severity: 0=Not classified, 1=Information, 2=Warning, 3=Average,
# 4=High, 5=Disaster. Only this and above open a GLPI ticket.
MIN_SEVERITY = '3'

# name -> macro value, matches the header comment in zabbix_mediatype_glpi.js
MACRO_PARAMS = {
    'event_id': '{EVENT.ID}',
    'event_name': '{EVENT.NAME}',
    'event_severity': '{EVENT.SEVERITY}',
    'event_status': '{EVENT.STATUS}',
    'event_value': '{EVENT.VALUE}',
    'event_update_status': '{EVENT.UPDATE.STATUS}',
    'event_recovery_value': '{EVENT.RECOVERY.VALUE}',
    'event_recovery_date': '{EVENT.RECOVERY.DATE}',
    'event_recovery_time': '{EVENT.RECOVERY.TIME}',
    'event_date': '{EVENT.DATE}',
    'event_time': '{EVENT.TIME}',
    'event_duration': '{EVENT.DURATION}',
    'event_tags': '{EVENT.TAGS}',
    'event_ack_status': '{EVENT.ACK.STATUS}',
    'trigger_id': '{TRIGGER.ID}',
    'trigger_name': '{TRIGGER.NAME}',
    'trigger_description': '{TRIGGER.DESCRIPTION}',
    'trigger_status': '{TRIGGER.STATUS}',
    'trigger_severity': '{TRIGGER.SEVERITY}',
    'host_name': '{HOST.NAME}',
    'host_id': '{HOST.ID}',
    'host_ip': '{HOST.IP}',
    'host_dns': '{HOST.DNS}',
    'host_conn': '{HOST.CONN}',
    'item_name': '{ITEM.NAME}',
    'item_value': '{ITEM.VALUE}',
    'alert_subject': '{ALERT.SUBJECT}',
    'alert_message': '{ALERT.MESSAGE}',
    'ack_message': '{ACK.MESSAGE}',
    'ack_user': '{USER.FULLNAME}',
}

SCRIPT_PATH = Path('/app/zabbix_mediatype_glpi.js')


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
                'subject': 'Problem: {EVENT.NAME}',
                'message': '{ALERT.MESSAGE}',
            },
            {
                'eventsource': 0, 'recovery': 1,
                'subject': 'Resolved: {EVENT.NAME}',
                'message': '{ALERT.MESSAGE}',
            },
            {
                'eventsource': 0, 'recovery': 2,
                'subject': 'Update: {EVENT.NAME}',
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
        # other media types attached (e.g. RCA Analysis) by the time this runs.
        'selectMedias': 'extend',
    })[0]
    existing_medias = user.get('medias', [])
    existing_ids = {m['mediatypeid'] for m in existing_medias}

    if mediatypeid in existing_ids:
        logger.info(f"User '{ALERT_ZABBIX_USER}' already has the GLPI media type attached")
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
        'sendto': 'glpi-webhook',  # not used by webhook media types, but required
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
        'pause_suppressed': 0,  # tickets should still open/close during maintenance
        'notify_if_canceled': 1,
        # Only Average/Medium severity and above create a GLPI ticket --
        # Not classified/Information/Warning just stay visible in Zabbix's
        # own Problems view. Without this every minor blip opened a ticket,
        # drowning out the ones that actually needed a technician.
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
        # Recovery/update messages reuse the same recipients (and media)
        # that received the original problem message above -- the API
        # rejects 'mediatypeid'/'opmessage_usr' on recovery operations, and
        # 'opmessage_usr' on update operations, for exactly that reason.
        'recovery_operations': [{
            'operationtype': 11,  # send recovery message
            'opmessage': {'default_msg': 1},
        }],
        'update_operations': [{
            'operationtype': 12,  # send update message
            'opmessage': {'default_msg': 1, 'mediatypeid': mediatypeid},
        }],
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
    if not GLPI_APP_TOKEN or not GLPI_USER_TOKEN:
        logger.info("GLPI_APP_TOKEN/GLPI_USER_TOKEN not set in .env -- skipping. "
                     "Run ./setup_glpi_api.sh first, then re-run this script.")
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

    logger.info("GLPI webhook wiring complete. New/resolved problems will now create/close "
                "GLPI tickets. Check Alerts > Actions > Trigger actions in the Zabbix UI to "
                "review, and Reports > Action log if a ticket doesn't show up as expected.")


if __name__ == '__main__':
    main()
