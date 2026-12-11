#!/usr/bin/env python3
"""Wazuh -> Teams + Email notifier (Sysnet).
Every run: fetch alerts with rule.level >= MIN_LEVEL newer than the last run from the indexer
(read-only user portal_ro), send ONE digest to Teams (Adaptive Card) and ONE email.
Config is read from zabbix-stack/.env (SMTP_*, TEAMS_WEBHOOK_URL, STATUS_REPORT_EMAILS)
and wazuh .env (PORTAL_INDEXER_PASSWORD). Usage: wazuh_alert_notify.py [--test]"""
import json, os, ssl, sys, smtplib, base64, urllib.request, datetime as dt
from email.mime.text import MIMEText
MIN_LEVEL = int(os.environ.get("WAZUH_NOTIFY_MIN_LEVEL", "12"))
MAX_ITEMS = 25
STATE = "/var/lib/wazuh-alerter/state.json"

def envfile(p):
    d = {}
    for l in open(p):
        l = l.strip()
        if l and not l.startswith("#") and "=" in l:
            k, v = l.split("=", 1); d[k.strip()] = v.strip().strip("\x27'")
    return d
STACK = os.environ.get("STACK_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
Z = envfile(os.path.join(STACK, ".env"))
DASH = f"https://{Z.get('SERVER_IP', 'localhost')}/wazuh/app/threat-hunting"
W = envfile("/opt/wazuh-poc/wazuh-docker/single-node/.env")
CTX = ssl.create_default_context(cafile="/opt/wazuh-poc/wazuh-docker/single-node/config/wazuh_indexer_ssl_certs/root-ca.pem")
CTX.check_hostname = False

def fetch(since):
    q = {"size": MAX_ITEMS, "sort": [{"timestamp": "asc"}],
         "query": {"bool": {"filter": [{"range": {"rule.level": {"gte": MIN_LEVEL}}},
                                       {"range": {"timestamp": {"gt": since}}}]}},
         "_source": ["timestamp", "rule.id", "rule.level", "rule.description", "rule.mitre.tactic", "agent.name", "agent.id", "data.srcip", "data.dstuser", "location", "full_log"]}
    auth = base64.b64encode(f"{'portal_ro'}:{W.get('PORTAL_INDEXER_PASSWORD') or W['PORTAL_WAZUH_INDEXER_PASSWORD']}".encode()).decode()
    r = urllib.request.Request("https://127.0.0.1:9200/wazuh-alerts-*/_search", data=json.dumps(q).encode(),
                               headers={"Content-Type": "application/json", "Authorization": "Basic " + auth})
    d = json.load(urllib.request.urlopen(r, context=CTX, timeout=30))
    return [h["_source"] for h in d["hits"]["hits"]], d["hits"]["total"]["value"]

def line(a):
    src = (a.get("data") or {}).get("srcip")
    return f"[L{a['rule']['level']}] {a['rule']['description']} | agent: {a.get('agent',{}).get('name','?')}" + (f" | src: {src}" if src else "") + f" | rule {a['rule']['id']} | {a['timestamp'][:19]}"

def teams(title, lines):
    url = Z.get("TEAMS_WEBHOOK_URL")
    if not url: return "teams: skipped (no URL)"
    body = [{"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "color": "Attention", "wrap": True}]
    body += [{"type": "TextBlock", "text": "- " + l, "wrap": True, "spacing": "Small"} for l in lines]
    card = {"type": "AdaptiveCard", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "version": "1.4", "body": body,
            "actions": [{"type": "Action.OpenUrl", "title": "Open Wazuh", "url": DASH}]}
    r = urllib.request.Request(url, data=json.dumps({"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}).encode(),
                               headers={"Content-Type": "application/json"})
    return f"teams: HTTP {urllib.request.urlopen(r, timeout=30).status}"

def email(title, lines):
    to = [x.strip() for x in (Z.get("WAZUH_ALERT_EMAILS") or Z.get("STATUS_REPORT_EMAILS", "")).split(",") if x.strip()]
    if not (to and Z.get("SMTP_HOST")): return "email: skipped (no SMTP/recipients)"
    m = MIMEText("\n".join(lines) + f"\n\nOpen Wazuh: {DASH}\n(Automated Wazuh SIEM notification, level >= {MIN_LEVEL})")
    m["Subject"], m["From"], m["To"] = title, Z.get("SMTP_FROM", Z.get("SMTP_USER")), ", ".join(to)
    with smtplib.SMTP(Z["SMTP_HOST"], int(Z.get("SMTP_PORT", 587)), timeout=30) as s:
        s._host = Z.get("SMTP_TLS_NAME", Z["SMTP_HOST"])
        s.starttls(context=ssl.create_default_context())
        if Z.get("SMTP_USER"): s.login(Z["SMTP_USER"], Z["SMTP_PASSWORD"])
        s.sendmail(m["From"], to, m.as_string())
    return f"email: sent to {len(to)}"

# ── GLPI auto-ticket for critical alerts (level >= TICKET_LEVEL) ─────────────
TICKET_LEVEL = int(os.environ.get("WAZUH_TICKET_MIN_LEVEL", "12"))
TICKET_DEDUP_SEC = 6 * 3600   # same rule + same source/IP -> one ticket per 6h
_GLPI_PY = """
import json, sys
from glpi_client import GLPIClient
d = json.load(sys.stdin)
with GLPIClient() as g:
    tid = g.create_ticket(name=d["name"], content=d["content"], urgency=d["urgency"], priority=d["urgency"])
    if tid and d.get("close"):
        g.close_ticket(tid, d["close"])
print(json.dumps({"id": tid}))
"""
import html, subprocess

def glpi_ticket(a, close=None):
    src = a.get("agent", {}).get("name", "?")
    if a.get("agent", {}).get("id") == "000" and a.get("location"):
        src = a["location"]
    srcip = (a.get("data") or {}).get("srcip") or "-"
    lvl = a["rule"]["level"]
    rows = [("Wazuh rule", f"{a['rule']['id']} (level {lvl})"), ("Description", a["rule"]["description"]),
            ("Reported by", src), ("Source IP", srcip), ("User", (a.get("data") or {}).get("dstuser") or "-"),
            ("Time (UTC)", a["timestamp"][:19]),
            ("MITRE", ", ".join((a["rule"].get("mitre") or {}).get("tactic") or []) or "-")]
    body = "<p><b>Wazuh SIEM security alert</b></p><table border='1' cellpadding='4'>" + "".join(
        f"<tr><td><b>{html.escape(k)}</b></td><td>{html.escape(str(v))}</td></tr>" for k, v in rows) + "</table>"
    if a.get("full_log"):
        body += "<p><b>Raw log</b></p><pre>" + html.escape(a["full_log"][:2000]) + "</pre>"
    body += f"<p>Investigate: <a href='{DASH}'>{DASH}</a></p>"
    payload = {"name": f"[SIEM L{lvl}] {a['rule']['description'][:120]} - {src}", "content": body,
               "urgency": 5 if lvl >= 13 else 4, "close": close}
    r = subprocess.run(["docker", "exec", "-i", "-w", "/app", "glpi-webhook", "python", "-c", _GLPI_PY],
                       input=json.dumps(payload), capture_output=True, text=True, timeout=60)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1]).get("id")
    except Exception:
        print("glpi error:", (r.stderr or r.stdout)[-300:])
        return None

def tickets_for(alerts, st):
    seen = st.setdefault("tickets", {})
    now = dt.datetime.now().timestamp()
    out = []
    for k in [k for k, t in seen.items() if now - t > TICKET_DEDUP_SEC]:
        del seen[k]
    for a in alerts:
        if a["rule"]["level"] < TICKET_LEVEL:
            continue
        key = f"{a['rule']['id']}|{(a.get('data') or {}).get('srcip') or ''}|{a.get('agent', {}).get('name')}|{a.get('location')}"
        if key in seen:
            continue
        tid = glpi_ticket(a)
        if tid:
            seen[key] = now
            out.append(tid)
    return out

def main():
    os.makedirs(os.path.dirname(STATE), mode=0o700, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    if "--test-glpi" in sys.argv:
        a = {"timestamp": now, "rule": {"id": "100201", "level": 13, "description": "[TEST] Wazuh to GLPI integration check (auto-closed)",
             "mitre": {"tactic": ["Credential Access"]}}, "agent": {"id": "000", "name": "wazuh.manager"},
             "location": "172.16.21.1", "data": {"srcip": "192.0.2.10"}, "full_log": "test event - safe to ignore"}
        print("glpi test ticket:", glpi_ticket(a, close="Test ticket from Wazuh integration setup - closed automatically."))
        return
    if "--test" in sys.argv:
        t = "[TEST] Wazuh SIEM alerting is configured"
        l = [f"Test from Wazuh notifier on zabbixnic. Real alerts (level >= {MIN_LEVEL}: brute force, ransomware, privilege escalation, malware...) will arrive here."]
        print(teams(t, l)); print(email(t, l)); return
    st = json.load(open(STATE)) if os.path.exists(STATE) else {"since": now}
    alerts, total = fetch(st["since"])
    if alerts:
        lines = [line(a) for a in alerts]
        if total > len(alerts): lines.append(f"... and {total-len(alerts)} more, see dashboard")
        title = f"Wazuh SIEM: {total} high-severity alert(s) (max level {max(a['rule']['level'] for a in alerts)})"
        tk = tickets_for(alerts, st)
        if tk: lines.append('GLPI ticket(s) created: ' + ', '.join(f'#{t}' for t in tk))
        res = [teams(title, lines), email(title, lines), f'glpi: {len(tk)} ticket(s)']
        st["since"] = alerts[-1]["timestamp"] if total <= len(alerts) else now
        print(dt.datetime.now().isoformat(timespec="seconds"), total, "alerts;", "; ".join(res))
    json.dump(st, open(STATE, "w"))
main()
