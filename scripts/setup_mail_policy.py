#!/usr/bin/env python3
"""
Email only for problems that LAST: the "Report problems to Zabbix
administrators" action sends its email after ALERT_MAIL_DELAY (default 5m)
instead of instantly. If the problem resolves before that, Zabbix cancels
the escalation -- no problem email, and (because the recovery step is
"notify all involved") no recovery email either.

Why: after the correlation fix, ~60% of the remaining emails were for
problems that cleared by themselves in under 5 minutes (switch access ports
flapping, ICMP loss over the VPN). They stay visible in the Zabbix
dashboard and still raise GLPI tickets -- they just don't email anyone.

Also pins the action's email to the "sysnet mail" media type (not "all
media"), so it never re-sends through the GLPI/RCA webhooks on the Admin
user (that doubled every GLPI/RCA call).

Also makes sure the media type has a Recovery and an Update message
template: it was set up by hand with only a Problem one, so every
"Resolved" email failed with "No message defined for media type" (~150 a
day, found 2026-10-16). Existing templates are left untouched.

Run: docker compose run --rm zabbix-automation python setup_mail_policy.py
"""

import os

from zbx_client import get_client, logger

ACTION = 'Report problems to Zabbix administrators'
MEDIA = 'sysnet mail'
DELAY = os.environ.get('ALERT_MAIL_DELAY', '').strip() or '5m'

# eventsource 0 (triggers): recovery 1 = recovery message, 2 = update message
MISSING_TEMPLATES = {
    '1': {'subject': 'Resolved in {EVENT.DURATION}: {EVENT.NAME}',
          'message': 'Problem has been resolved at {EVENT.RECOVERY.TIME} on {EVENT.RECOVERY.DATE}\r\n'
                     'Problem name: {EVENT.NAME}\r\n'
                     'Problem duration: {EVENT.DURATION}\r\n'
                     'Host: {HOST.NAME} ({HOST.IP})\r\n'
                     'Severity: {EVENT.SEVERITY}\r\n'
                     'Original problem ID: {EVENT.ID}\r\n'
                     '{TRIGGER.URL}'},
    '2': {'subject': 'Updated problem in {EVENT.AGE}: {EVENT.NAME}',
          'message': '{USER.FULLNAME} {EVENT.UPDATE.ACTION} problem at {EVENT.UPDATE.DATE} {EVENT.UPDATE.TIME}.\r\n'
                     '{EVENT.UPDATE.MESSAGE}\r\n\r\n'
                     'Current problem status is {EVENT.STATUS}, age is {EVENT.AGE}, acknowledged: {EVENT.ACK.STATUS}.\r\n'
                     'Host: {HOST.NAME} ({HOST.IP})'},
}


def ensure_message_templates(client, mediatypeid):
    mt = client.call('mediatype.get', {'output': ['mediatypeid'], 'mediatypeids': [mediatypeid],
                                       'selectMessageTemplates': 'extend'})[0]
    templates = [{k: t[k] for k in ('eventsource', 'recovery', 'subject', 'message')} for t in mt['message_templates']]
    have = {(t['eventsource'], t['recovery']) for t in templates}
    added = [r for r in MISSING_TEMPLATES if ('0', r) not in have]
    if not added:
        logger.info(f"'{MEDIA}' already has problem/recovery/update message templates")
        return
    templates += [{'eventsource': '0', 'recovery': r, **MISSING_TEMPLATES[r]} for r in added]
    client.call('mediatype.update', {'mediatypeid': mediatypeid, 'message_templates': templates})
    names = {'1': 'recovery', '2': 'update'}
    logger.info(f"'{MEDIA}': added missing {', '.join(names[r] for r in added)} message template(s)")


def main():
    client = get_client()
    actions = client.call('action.get', {'output': ['actionid', 'esc_period'], 'filter': {'name': ACTION, 'eventsource': 0},
                                         'selectOperations': 'extend'})
    if not actions:
        logger.warning(f"Action '{ACTION}' not found -- nothing to do")
        return
    action = actions[0]
    media = client.call('mediatype.get', {'output': ['mediatypeid'], 'filter': {'name': MEDIA}})
    if not media:
        logger.warning(f"Media type '{MEDIA}' not found -- nothing to do")
        return
    mediatypeid = media[0]['mediatypeid']
    ensure_message_templates(client, mediatypeid)

    msg_ops = [o for o in action['operations'] if o['operationtype'] == '0']
    if action['esc_period'] == DELAY and msg_ops and all(
            o['esc_step_from'] == '2' and o['esc_step_to'] == '2' and o['opmessage'].get('mediatypeid') == mediatypeid
            for o in msg_ops):
        # Don't rewrite an action that is already right: action.update
        # replaces its operations, which can disturb running escalations.
        logger.info(f"'{ACTION}': already emails via '{MEDIA}' after {DELAY} (unchanged)")
        return

    ops = []
    for o in action['operations']:
        op = {'operationtype': o['operationtype'], 'esc_period': '0', 'evaltype': o.get('evaltype', '0')}
        if o['operationtype'] == '0':  # send message
            # step 1 lasts DELAY; the email goes out at step 2 only if the
            # problem is still open by then.
            op.update({'esc_step_from': '2', 'esc_step_to': '2'})
            msg = {'default_msg': o['opmessage'].get('default_msg', '1'), 'mediatypeid': mediatypeid}
            if msg['default_msg'] != '1':
                msg.update({'subject': o['opmessage'].get('subject', ''), 'message': o['opmessage'].get('message', '')})
            op['opmessage'] = msg
            op['opmessage_grp'] = [{'usrgrpid': g['usrgrpid']} for g in o.get('opmessage_grp', [])]
            op['opmessage_usr'] = [{'userid': u['userid']} for u in o.get('opmessage_usr', [])]
        else:
            op.update({k: o[k] for k in ('esc_step_from', 'esc_step_to') if k in o})
            for k in ('opcommand', 'opcommand_hst', 'opcommand_grp', 'opconditions'):
                if o.get(k):
                    op[k] = o[k]
        ops.append(op)

    client.call('action.update', {'actionid': action['actionid'], 'esc_period': DELAY, 'operations': ops})
    logger.info(f"'{ACTION}': email via '{MEDIA}' only after the problem has lasted {DELAY} "
                f"(was esc_period={action['esc_period']}, immediate).")


if __name__ == '__main__':
    main()
