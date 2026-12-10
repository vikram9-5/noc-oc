#!/usr/bin/env python3
"""
Action routing: wires up Zabbix Alerts so problems actually notify someone,
routed by the tags scripts/zabbix_tagger.py already applies (scope=availability)
and by trigger severity -- instead of tags sitting there unused for filtering only.

What it does (all idempotent -- safe to re-run):
  1. If SMTP_HOST is set in .env: creates/updates an "Email" media type.
  2. If TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID are set: creates/updates a
     "Telegram" webhook media type (a small built-in script that POSTs to
     the Telegram Bot API -- no external dependency).
  3. Attaches whichever media type(s) got configured to the ALERT_ZABBIX_USER
     (default: Admin).
  4. Creates/updates TWO severity-tiered actions (NOC "Alert Improvement"
     spec: repeat cadence differs by severity, so one action can't do this
     -- each severity tier needs its own esc_period):

     - "Notify: Critical problems (repeat every {ALERT_CRITICAL_REPEAT_MIN}m)"
       Fires when EITHER the problem carries tag scope=availability (set by
       zabbix_tagger.py on host-down/unreachable-style triggers -- a host
       being down is always critical regardless of the trigger's own
       severity setting) OR trigger severity is High or Disaster.
     - "Notify: Warning problems (repeat every {ALERT_WARNING_REPEAT_MIN}m)"
       Fires when trigger severity is Warning or Average.

     Both: send a message (all configured media) to ALERT_ZABBIX_USER,
     REPEAT that notification every N minutes for as long as the problem
     stays open (esc_step_to=0 on the operation -- see NOTIFY_REPEAT_STEPS
     below), skip notifying while the problem is suppressed by a
     maintenance window (pause_suppressed=1), and send a recovery message
     when the problem resolves.

     An older single-action version of this script ("Notify: availability
     & high-severity problems", no repeat) is deleted if found, since these
     two actions supersede it -- see delete_legacy_action().

Condition/operation type codes used below are cross-checked against
Zabbix's official API changelog (ZBXNEXT-2087, which introduced tag
conditions 25/26) and a verified working action.create payload, not
guessed -- see PRODUCTION_CHECKLIST.md for the sources if you want to
audit them yourself. The repeat mechanism (esc_step_to=0 = "keep repeating
this step, using the default operation step duration, until the problem
resolves") is documented Zabbix escalation behaviour but -- like the rest
of this file -- untested against a live instance from here (sandboxed,
no network route to the server). Check Alerts > Actions > Trigger actions
after the first run to confirm the repeat actually fires as expected.

If NEITHER SMTP_HOST nor TELEGRAM_BOT_TOKEN/CHAT_ID are set in .env, this
script logs what it would do and exits cleanly (does not fail the
zabbix-automation pipeline) -- alerting is opt-in.
"""

import os
from zbx_client import get_client, logger

SMTP_HOST = os.environ.get('SMTP_HOST', '').strip()
SMTP_PORT = os.environ.get('SMTP_PORT', '587').strip()
SMTP_USER = os.environ.get('SMTP_USER', '').strip()
SMTP_PASSWORD = os.environ.get('SMTP_PASSWORD', '').strip()
SMTP_FROM = os.environ.get('SMTP_FROM', '').strip()
ALERT_EMAIL_TO = os.environ.get('ALERT_EMAIL_TO', '').strip()

TELEGRAM_BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
TELEGRAM_CHAT_ID = os.environ.get('TELEGRAM_CHAT_ID', '').strip()

ALERT_ZABBIX_USER = os.environ.get('ALERT_ZABBIX_USER', 'Admin').strip()

# NOC "Alert Improvement" spec: Warning-tier alerts renotify hourly,
# Critical-tier every 15 minutes (Critical needs faster human attention).
ALERT_WARNING_REPEAT_MIN = os.environ.get('ALERT_WARNING_REPEAT_MIN', '60').strip()
ALERT_CRITICAL_REPEAT_MIN = os.environ.get('ALERT_CRITICAL_REPEAT_MIN', '15').strip()

EMAIL_MEDIATYPE_NAME = 'Email (auto-configured)'
TELEGRAM_MEDIATYPE_NAME = 'Telegram (auto-configured)'
LEGACY_ACTION_NAME = 'Notify: availability & high-severity problems'
CRITICAL_ACTION_NAME = f'Notify: Critical problems (repeat every {ALERT_CRITICAL_REPEAT_MIN}m)'
WARNING_ACTION_NAME = f'Notify: Warning problems (repeat every {ALERT_WARNING_REPEAT_MIN}m)'

# esc_step_to=0 on the last (only) operation step means "repeat this step
# for as long as the problem is open", using the action's esc_period as the
# repeat interval. esc_step_from/to are 1-indexed and inclusive.
NOTIFY_REPEAT_STEPS = {'esc_step_from': 1, 'esc_step_to': 0}

# Minimal, self-contained Telegram webhook script (no external deps) --
# posts {ALERT.SUBJECT}/{ALERT.MESSAGE} to the Telegram Bot API.
TELEGRAM_WEBHOOK_SCRIPT = r"""
try {
    var params = JSON.parse(value);
    var req = new HttpRequest();
    req.addHeader('Content-Type: application/json');

    var text = params.subject ? (params.subject + '\n\n' + params.message) : params.message;
    var payload = JSON.stringify({
        chat_id: params.chat_id,
        text: text,
        disable_web_page_preview: true
    });

    var resp = req.post('https://api.telegram.org/bot' + params.token + '/sendMessage', payload);

    if (req.getStatus() < 200 || req.getStatus() >= 300) {
        throw 'Telegram API returned HTTP ' + req.getStatus() + ': ' + resp;
    }
    return 'OK';
} catch (error) {
    Zabbix.log(4, '[Telegram Webhook] ERROR: ' + error);
    throw 'Failed: ' + error;
}
""".strip()


def ensure_email_mediatype(client):
    existing = client.call('mediatype.get', {
        'output': ['mediatypeid'],
        'filter': {'name': [EMAIL_MEDIATYPE_NAME]},
    }) or []

    payload = {
        'name': EMAIL_MEDIATYPE_NAME,
        'type': 0,  # EMAIL
        'smtp_server': SMTP_HOST,
        'smtp_port': SMTP_PORT,
        'smtp_helo': SMTP_HOST.split(':')[0] if SMTP_HOST else 'localhost',
        'smtp_email': SMTP_FROM or f'noreply@{SMTP_HOST}',
        'smtp_security': 1,  # STARTTLS
        'smtp_authentication': 1 if SMTP_USER else 0,
        'username': SMTP_USER,
        'passwd': SMTP_PASSWORD,
        'message_format': 1,  # HTML (Zabbix 7.0 renamed content_type -> message_format)
        'status': 0,  # enabled
        # Zabbix 6.4+ has no action-level default message (def_shortdata/
        # def_longdata were removed from the API) -- the message an
        # operation with opmessage.default_msg=1 actually sends comes from
        # here instead. Overriding the built-in template to add {HOST.IP}:
        # a bare {HOST.NAME} forces whoever gets the alert to go look the
        # device up before they can even ping it.
        'message_templates': [
            {
                'eventsource': '0', 'recovery': '0',
                'subject': 'Problem: {EVENT.NAME}',
                'message': 'Problem started at {EVENT.TIME} on {EVENT.DATE}\r\n'
                           'Problem name: {EVENT.NAME}\r\n'
                           'Host: {HOST.NAME} ({HOST.IP})\r\n'
                           'Severity: {EVENT.SEVERITY}\r\n'
                           'Operational data: {EVENT.OPDATA}\r\n'
                           'Original problem ID: {EVENT.ID}\r\n'
                           '{TRIGGER.URL}',
            },
            {
                'eventsource': '0', 'recovery': '1',
                'subject': 'Resolved in {EVENT.DURATION}: {EVENT.NAME}',
                'message': 'Problem has been resolved at {EVENT.RECOVERY.TIME} on {EVENT.RECOVERY.DATE}\r\n'
                           'Problem name: {EVENT.NAME}\r\n'
                           'Problem duration: {EVENT.DURATION}\r\n'
                           'Host: {HOST.NAME} ({HOST.IP})\r\n'
                           'Severity: {EVENT.SEVERITY}\r\n'
                           'Original problem ID: {EVENT.ID}\r\n'
                           '{TRIGGER.URL}',
            },
        ],
    }

    if existing:
        mediatypeid = existing[0]['mediatypeid']
        payload['mediatypeid'] = mediatypeid
        client.call('mediatype.update', payload)
        logger.info(f"Updated email media type (id={mediatypeid})")
    else:
        result = client.call('mediatype.create', payload)
        mediatypeid = result['mediatypeids'][0]
        logger.info(f"Created email media type (id={mediatypeid})")
    return mediatypeid


def ensure_telegram_mediatype(client):
    existing = client.call('mediatype.get', {
        'output': ['mediatypeid'],
        'filter': {'name': [TELEGRAM_MEDIATYPE_NAME]},
    }) or []

    payload = {
        'name': TELEGRAM_MEDIATYPE_NAME,
        'type': 4,  # WEBHOOK
        'script': TELEGRAM_WEBHOOK_SCRIPT,
        'parameters': [
            {'name': 'token', 'value': TELEGRAM_BOT_TOKEN},
            {'name': 'chat_id', 'value': TELEGRAM_CHAT_ID},
            {'name': 'subject', 'value': '{ALERT.SUBJECT}'},
            {'name': 'message', 'value': '{ALERT.MESSAGE}'},
        ],
        'process_tags': 1,
        'status': 0,  # enabled
    }

    if existing:
        mediatypeid = existing[0]['mediatypeid']
        payload['mediatypeid'] = mediatypeid
        client.call('mediatype.update', payload)
        logger.info(f"Updated Telegram webhook media type (id={mediatypeid})")
    else:
        result = client.call('mediatype.create', payload)
        mediatypeid = result['mediatypeids'][0]
        logger.info(f"Created Telegram webhook media type (id={mediatypeid})")
    return mediatypeid


def ensure_user_media(client, userid, mediatype_configs):
    """mediatype_configs: list of (mediatypeid, sendto) tuples to make sure the user has."""
    user = client.call('user.get', {
        'output': ['userid'],
        'userids': [userid],
        'selectMedias': ['mediatypeid', 'sendto'],
    })[0]
    existing_ids = {m['mediatypeid'] for m in user.get('medias', [])}

    new_medias = list(user.get('medias', []))
    changed = False
    for mediatypeid, sendto in mediatype_configs:
        if mediatypeid in existing_ids:
            continue
        new_medias.append({
            'mediatypeid': mediatypeid,
            'sendto': sendto,
            'active': 0,  # enabled
            'severity': 63,  # all severities (bitmask)
            'period': '1-7,00:00-24:00',  # always
        })
        changed = True

    if changed:
        client.call('user.update', {'userid': userid, 'medias': new_medias})
        logger.info(f"Attached {len(mediatype_configs)} media type(s) to user '{ALERT_ZABBIX_USER}'")
    else:
        logger.info(f"User '{ALERT_ZABBIX_USER}' already has the configured media")


def delete_legacy_action(client):
    """The old single-action version of this script (no repeat, one
    combined severity tier) is superseded by ensure_tiered_actions() below
    -- remove it so it doesn't keep double-notifying alongside the new
    two-tier setup. Only ever touches the action by its exact old name, so
    this can't catch anything a human created by hand."""
    existing = client.call('action.get', {
        'output': ['actionid'],
        'filter': {'name': [LEGACY_ACTION_NAME]},
    }) or []
    if not existing:
        return
    actionid = existing[0]['actionid']
    client.call('action.delete', [actionid])
    logger.info(f"Deleted legacy action '{LEGACY_ACTION_NAME}' (id={actionid}) -- "
                f"superseded by the severity-tiered actions below")


def ensure_action(client, userid, name, esc_period, filter_conditions, filter_evaltype):
    existing = client.call('action.get', {
        'output': ['actionid'],
        'filter': {'name': [name]},
    }) or []

    payload = {
        'name': name,
        'eventsource': 0,  # trigger-based
        'status': 0,  # enabled
        'esc_period': esc_period,  # default step duration = the repeat interval
        'pause_suppressed': 1,  # don't notify during maintenance windows
        'filter': {
            'evaltype': filter_evaltype,
            'conditions': filter_conditions,
        },
        # NOTE: no action-level default message here (def_shortdata/
        # def_longdata don't exist in the API from Zabbix 6.4+) -- each
        # operation's opmessage.default_msg=1 below pulls its text from
        # the target media type's own Message templates instead. See
        # ensure_email_mediatype()'s message_templates for where {HOST.IP}
        # actually gets added.
        'operations': [
            {
                'operationtype': 0,  # send message
                'esc_step_from': NOTIFY_REPEAT_STEPS['esc_step_from'],
                'esc_step_to': NOTIFY_REPEAT_STEPS['esc_step_to'],  # 0 = repeat until resolved
                'esc_period': '0',  # inherit the action's esc_period as the repeat interval
                'opmessage': {'default_msg': 1, 'mediatypeid': '0'},  # '0' = all of the user's configured media
                'opmessage_usr': [{'userid': userid}],
            }
        ],
        'recovery_operations': [
            {
                'operationtype': 11,  # notify everyone who got the problem message
                # no mediatypeid: Zabbix 7.x rejects it for type 11, which
                # reuses whatever media the problem notification went out on
                'opmessage': {'default_msg': 1},
            }
        ],
    }

    if existing:
        actionid = existing[0]['actionid']
        payload['actionid'] = actionid
        client.call('action.update', payload)
        logger.info(f"Updated action '{name}' (id={actionid}, repeat every {esc_period})")
    else:
        result = client.call('action.create', payload)
        logger.info(f"Created action '{name}' (id={result['actionids'][0]}, repeat every {esc_period})")


def ensure_tiered_actions(client, userid):
    delete_legacy_action(client)

    # Critical tier: High/Disaster severity, OR any availability-tagged
    # problem (host down is always critical, whatever severity the
    # individual trigger happens to be set to).
    ensure_action(
        client, userid,
        name=CRITICAL_ACTION_NAME,
        esc_period=f'{ALERT_CRITICAL_REPEAT_MIN}m',
        filter_evaltype=2,  # Or
        filter_conditions=[
            {'conditiontype': 26, 'operator': 0, 'value': 'scope', 'value2': 'availability'},
            {'conditiontype': 4, 'operator': 5, 'value': '4'},  # severity >= High
        ],
    )

    # Warning tier: Warning or Average severity. (Zabbix has no built-in
    # "Critical" severity name -- High+Disaster is treated as the NOC's
    # "Critical" tier above, Warning+Average as its "Warning" tier here.)
    ensure_action(
        client, userid,
        name=WARNING_ACTION_NAME,
        esc_period=f'{ALERT_WARNING_REPEAT_MIN}m',
        filter_evaltype=2,  # Or
        filter_conditions=[
            {'conditiontype': 4, 'operator': 0, 'value': '2'},  # severity == Warning
            {'conditiontype': 4, 'operator': 0, 'value': '3'},  # severity == Average
        ],
    )


def main():
    if not SMTP_HOST and not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        logger.info("No SMTP_HOST or TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID set in .env -- "
                     "skipping alert routing setup. Fill either in .env and re-run "
                     "(docker compose run --rm zabbix-automation python setup_alerting.py) "
                     "to enable notifications.")
        return

    client = get_client()

    users = client.call('user.get', {
        'output': ['userid'],
        'filter': {'username': [ALERT_ZABBIX_USER]},
    }) or []
    if not users:
        logger.warning(f"Zabbix user '{ALERT_ZABBIX_USER}' not found -- skipping alert setup. "
                        f"Set ALERT_ZABBIX_USER in .env to an existing username.")
        return
    userid = users[0]['userid']

    mediatype_configs = []
    if SMTP_HOST:
        mediatypeid = ensure_email_mediatype(client)
        recipient = ALERT_EMAIL_TO or SMTP_FROM
        if recipient:
            mediatype_configs.append((mediatypeid, recipient))
        else:
            # Zabbix rejects a user media with an empty address, which used to
            # abort this whole script (and the tiered actions below with it).
            logger.warning("SMTP_HOST is set but ALERT_EMAIL_TO / SMTP_FROM are empty -- "
                           f"no email address added to '{ALERT_ZABBIX_USER}'. Set ALERT_EMAIL_TO "
                           "in .env and re-run to get problem emails.")
    else:
        logger.info("SMTP_HOST not set -- skipping email media type")

    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        mediatypeid = ensure_telegram_mediatype(client)
        mediatype_configs.append((mediatypeid, 'telegram'))
    else:
        logger.info("TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not set -- skipping Telegram media type")

    if mediatype_configs:
        ensure_user_media(client, userid, mediatype_configs)
    ensure_tiered_actions(client, userid)

    logger.info("Alert routing setup complete. Check Alerts > Actions > Trigger actions in the "
                "Zabbix UI to review/customize.")


if __name__ == '__main__':
    main()
