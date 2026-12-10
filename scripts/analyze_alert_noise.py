#!/usr/bin/env python3
"""
NOC "Alert Improvement" spec, items 1-2: analyze the last 30 days of
alerts and identify the top noisy/repeated ones -- the ones worth putting
through event_correlation.py, setup_trigger_dependencies.py, or a
threshold/sustained-window fix (setup_sustained_conditions.py), because
they're the ones actually burying the NOC in noise.

This is a REPORT, not a setup step -- it never changes anything in Zabbix,
so it does NOT run as part of the default zabbix-automation pipeline
(Dockerfile CMD). Run it on demand:

    docker compose run --rm zabbix-automation python analyze_alert_noise.py

Optional: ANALYZE_DAYS (default 30), ANALYZE_TOP_N (default 20) in .env or
as env vars, to look at a different window / show more or fewer rows.

Groups PROBLEM events by (host, trigger name) over the window and reports,
sorted by occurrence count:
  - how many times it fired
  - total time spent in problem state (still-open problems count time up
    to now)
  - average duration per occurrence
  - current severity

A trigger firing dozens of times in 30 days with short durations is the
classic "flapping" pattern event correlation or a sustained-condition
window fixes; a trigger open for a huge cumulative duration is more likely
a threshold that's simply wrong for that host.

--advise: additionally asks the local Ollama model (the portal's LLM_MODEL)
for a one-line fix suggestion per top-ANALYZE_ADVISE_N alert, given its
numbers and trigger expression, and posts the list to Teams if
TEAMS_WEBHOOK_URL is set. Still report-only -- nothing is applied. Weekly
cron (host crontab):

    0 9 * * 1 cd /home/rajeev/zabbix-stack && docker compose --profile tools run --rm --no-deps -T zabbix-automation python analyze_alert_noise.py --advise >> /var/log/zabbix-noise-advice.log 2>&1
"""

import os
import sys
import time
from collections import defaultdict

import requests

from zbx_client import get_client, logger

ANALYZE_DAYS = int(os.environ.get('ANALYZE_DAYS', '30'))
ANALYZE_TOP_N = int(os.environ.get('ANALYZE_TOP_N', '20'))
ANALYZE_ADVISE_N = int(os.environ.get('ANALYZE_ADVISE_N', '10'))
OLLAMA_URL = os.environ.get('OLLAMA_URL', 'http://ollama:11434')
LLM_MODEL = os.environ.get('LLM_MODEL', 'qwen2.5:3b-instruct-q4_K_M')
# Same context size as the portal/RCA so Ollama never reloads the model.
LLM_NUM_CTX = int(os.environ.get('LLM_NUM_CTX', '4096'))
TEAMS_WEBHOOK_URL = os.environ.get('TEAMS_WEBHOOK_URL', '').strip()

ADVICE_SYSTEM = (
    "You are a Zabbix monitoring expert reviewing a noisy alert for a NOC team. Given the "
    "alert's statistics and trigger expression, suggest ONE concrete fix in a single "
    "sentence of at most 30 words: e.g. raise/lower the threshold, use a longer "
    "min()/avg() window, add hysteresis (a recovery expression), add a dependency on the "
    "host's availability trigger, fix the device/polling, or leave it if it looks like a "
    "real recurring fault. Use only the data given. No markdown, no preamble."
)

SEVERITY_NAMES = {
    0: 'Not classified', 1: 'Information', 2: 'Warning',
    3: 'Average', 4: 'High', 5: 'Disaster',
}


def format_duration(seconds):
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def main():
    client = get_client()
    now = int(time.time())
    time_from = now - ANALYZE_DAYS * 86400

    # One day per event.get: a single 30-day call (~77k events here) runs
    # zabbix-web's PHP out of memory (128M) and comes back as HTTP 500.
    events = []
    recovery_clock = {}
    for chunk_from in range(time_from, now, 86400):
        chunk = client.call('event.get', {
            'output': ['eventid', 'clock', 'name', 'severity', 'r_eventid', 'objectid'],
            'selectHosts': ['name'],
            'source': 0,   # trigger events
            'object': 0,   # trigger
            'value': 1,    # PROBLEM events only (one row per time it fired)
            'time_from': chunk_from,
            'time_till': min(chunk_from + 86399, now),
        }) or []
        events.extend(chunk)

        # r_eventid points at the recovery event; fetch recovery clocks in bulk
        # so duration can be computed without an N+1 event.get per problem.
        recovery_ids = [e['r_eventid'] for e in chunk if e.get('r_eventid') and e['r_eventid'] != '0']
        if recovery_ids:
            recoveries = client.call('event.get', {
                'output': ['eventid', 'clock'],
                'eventids': recovery_ids,
            }) or []
            recovery_clock.update({r['eventid']: int(r['clock']) for r in recoveries})

    if not events:
        logger.info(f"No problem events in the last {ANALYZE_DAYS} day(s) -- nothing to analyze.")
        return

    groups = defaultdict(lambda: {'count': 0, 'total_duration': 0, 'severity': 0, 'triggerid': None})
    for e in events:
        host_name = e['hosts'][0]['name'] if e.get('hosts') else '?'
        key = (host_name, e['name'])
        g = groups[key]
        g['count'] += 1
        g['severity'] = max(g['severity'], int(e['severity']))
        g['triggerid'] = g['triggerid'] or e.get('objectid')

        start = int(e['clock'])
        r_eventid = e.get('r_eventid')
        end = recovery_clock.get(r_eventid, now) if r_eventid and r_eventid != '0' else now
        g['total_duration'] += max(0, end - start)

    ranked = sorted(groups.items(), key=lambda kv: kv[1]['count'], reverse=True)

    logger.info("=" * 100)
    logger.info(f"TOP {min(ANALYZE_TOP_N, len(ranked))} NOISIEST ALERTS -- last {ANALYZE_DAYS} day(s) "
                f"({len(events)} total problem events across {len(groups)} distinct host+trigger pairs)")
    logger.info("=" * 100)
    logger.info(f"{'#':>3}  {'Fires':>6}  {'Total open':>12}  {'Avg/fire':>10}  {'Severity':>13}  Host :: Trigger")
    for i, ((host_name, trigger_name), g) in enumerate(ranked[:ANALYZE_TOP_N], 1):
        avg = g['total_duration'] / g['count']
        logger.info(f"{i:>3}  {g['count']:>6}  {format_duration(g['total_duration']):>12}  "
                    f"{format_duration(avg):>10}  {SEVERITY_NAMES.get(g['severity'], g['severity']):>13}  "
                    f"{host_name} :: {trigger_name}")
    logger.info("=" * 100)

    flapping_threshold = 10
    flapping = [k for k, g in ranked if g['count'] >= flapping_threshold]
    if flapping:
        logger.info(f"{len(flapping)} host+trigger pair(s) fired >= {flapping_threshold} times in "
                     f"{ANALYZE_DAYS} days -- candidates for event correlation, a sustained-condition "
                     f"window (setup_sustained_conditions.py), or a threshold review.")

    if '--advise' in sys.argv[1:]:
        advise(client, ranked[:ANALYZE_ADVISE_N])


def ask_llm(prompt):
    resp = requests.post(f"{OLLAMA_URL}/api/chat", timeout=300, json={
        'model': LLM_MODEL,
        'messages': [{'role': 'system', 'content': ADVICE_SYSTEM}, {'role': 'user', 'content': prompt}],
        'stream': False,
        'keep_alive': '30m',
        'options': {'temperature': 0.2, 'num_ctx': LLM_NUM_CTX, 'num_predict': 120},
    })
    resp.raise_for_status()
    return resp.json()['message']['content'].strip()


def advise(client, top):
    triggerids = [g['triggerid'] for _, g in top if g['triggerid']]
    triggers = []
    if triggerids:
        triggers = client.call('trigger.get', {
            'output': ['triggerid', 'expression', 'recovery_expression', 'recovery_mode'],
            'triggerids': triggerids,
            'expandExpression': True,
            'selectDependencies': ['triggerid'],
        }) or []
    by_id = {t['triggerid']: t for t in triggers}

    advice = []
    for (host_name, trigger_name), g in top:
        t = by_id.get(g['triggerid'], {})
        prompt = (
            f"Host: {host_name}\nAlert: {trigger_name}\n"
            f"Severity: {SEVERITY_NAMES.get(g['severity'], g['severity'])}\n"
            f"Fired {g['count']} times in {ANALYZE_DAYS} days; total time open "
            f"{format_duration(g['total_duration'])}; average {format_duration(g['total_duration'] / g['count'])} per fire\n"
            f"Problem expression: {t.get('expression', 'unknown')}\n"
            f"Recovery expression: {t.get('recovery_expression') or 'none (recovers when problem expression is false)'}\n"
            f"Depends on other triggers: {'yes' if t.get('dependencies') else 'no'}"
        )
        try:
            text = ask_llm(prompt)
        except Exception as e:
            logger.warning(f"LLM advice failed for {host_name} :: {trigger_name}: {e}")
            continue
        advice.append((host_name, trigger_name, g['count'], text))

    logger.info("=" * 100)
    logger.info(f"AI SUGGESTIONS ({LLM_MODEL}) -- report only, nothing was changed in Zabbix")
    logger.info("=" * 100)
    for host_name, trigger_name, count, text in advice:
        logger.info(f"{host_name} :: {trigger_name} ({count}x)")
        logger.info(f"    -> {text}")

    if advice and TEAMS_WEBHOOK_URL:
        post_to_teams(advice)


def post_to_teams(advice):
    body = [
        {'type': 'TextBlock', 'weight': 'Bolder', 'size': 'Medium',
         'text': f"\U0001F50A Noisiest alerts -- last {ANALYZE_DAYS} days (AI suggestions)"},
        {'type': 'TextBlock', 'isSubtle': True, 'wrap': True, 'spacing': 'None',
         'text': "Suggestions from the local AI model -- review before changing anything in Zabbix."},
    ]
    for host_name, trigger_name, count, text in advice:
        body.append({'type': 'TextBlock', 'wrap': True, 'weight': 'Bolder', 'spacing': 'Medium',
                     'text': f"{host_name}: {trigger_name} ({count}x)"})
        body.append({'type': 'TextBlock', 'wrap': True, 'spacing': 'None', 'text': text})
    # Same attachments envelope as customer-portal/api/send_team_report.py
    # (what this channel's Power Automate flow expects).
    card = {
        'type': 'message',
        'attachments': [{
            'contentType': 'application/vnd.microsoft.card.adaptive',
            'content': {'type': 'AdaptiveCard', 'version': '1.4',
                        '$schema': 'http://adaptivecards.io/schemas/adaptive-card.json', 'body': body},
        }],
    }
    try:
        requests.post(TEAMS_WEBHOOK_URL, json=card, timeout=30).raise_for_status()
        logger.info("Posted AI noise suggestions to Teams")
    except Exception as e:
        logger.warning(f"Teams post failed: {e}")


if __name__ == '__main__':
    main()
