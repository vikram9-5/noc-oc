#!/usr/bin/env python3
"""
Security watchdog for the monitoring stack (every 5 min from cron). Posts a
Teams alert the first time each finding appears (repeats after 24 h while it
persists). Exit 2 when something is wrong.

Written after the 2026-10-15 compromise: the internet-facing Zabbix still
had Admin/zabbix, the attacker ran a dropper through script.execute on the
server and every agent host, and a cryptominer ran in zabbix-server for a
day before anyone noticed. Each check below would have caught one step:

  1. factory passwords accepted (Zabbix Admin/zabbix, Grafana admin/admin)
  2. Zabbix audit log: scripts created/executed, users or API tokens added
  3. global scripts re-enabled on zabbix-server (ZBX_ENABLEGLOBALSCRIPTS)
  4. miner-like processes anywhere on the host, containers included:
     executable deleted after start and living in /tmp, /var/tmp, /dev/shm,
     /var/lib/zabbix or a hidden directory, or a known miner command line

Run: python3 stack_security_watch.py [--no-teams]
"""
import argparse
import base64
import hashlib
import json
import os
import pathlib
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

ZABBIX_URL = "https://localhost/zabbix/api_jsonrpc.php"
GRAFANA_URL = "https://localhost/grafana/api/user"
STACK_DIR = pathlib.Path(__file__).resolve().parent.parent  # repo root (host-scripts/..)
STATE_FILE = STACK_DIR / ".state" / "security_watch.json"
AUDIT_WINDOW_S = 15 * 60  # overlaps the 5-min schedule; the state file dedups
REALERT_S = 24 * 3600

SUSPICIOUS_EXE = re.compile(r"^(/tmp/|/var/tmp/|/dev/shm/|/var/lib/zabbix/|.*/\.[^/]+/)")
MINER_CMDLINE = re.compile(r"xmrig|stratum\+tcp|cryptonight|randomx|--donate-level|c3pool|nanopool|minexmr", re.I)
# Zabbix auditlog: action 0 add, 7 execute; resourcetype 0 user, 25 script, 45 API token
AUDIT_ALERTS = {(7, 25): "script executed", (0, 25): "script created", (0, 0): "user created",
                (0, 45): "API token created"}


def _load_env(path) -> dict:
    out = {}
    try:
        for line in pathlib.Path(path).read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


_env = _load_env(STACK_DIR / ".env")
_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


def _post_json(url, payload, headers=None, timeout=30):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, context=_CTX, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def zbx(method, params, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    res = _post_json(ZABBIX_URL, {"jsonrpc": "2.0", "method": method, "params": params, "id": 1},
                     {"Content-Type": "application/json-rpc", **headers})
    if "error" in res:
        raise RuntimeError(f"{method}: {res['error'].get('data')}")
    return res["result"]


def check_default_passwords():
    findings = []
    # Check the stored bcrypt hash instead of calling user.login: every failed
    # probe login counted toward Admin's lockout (5 fails -> 30 s block), and
    # this ran every 5 min, so Admin -- and every service using it -- kept
    # getting locked out (2026-10-16).
    out = subprocess.run(["docker", "exec", "zabbix-postgres", "psql", "-U", "zabbix", "-d", "zabbix", "-Atc",
                          "select passwd from users where username='Admin'"],
                         capture_output=True, text=True, timeout=30)
    stored = out.stdout.strip()
    if stored:
        import bcrypt  # host package (python3-bcrypt)
        # PHP writes $2y$; python's bcrypt wants $2b$ (same algorithm)
        stored_b = re.sub(r"^\$2y\$", "$2b$", stored).encode()
        if bcrypt.checkpw(b"zabbix", stored_b):
            findings.append("Zabbix 'Admin' accepts the factory password 'zabbix'")
    auth = base64.b64encode(b"admin:admin").decode()
    req = urllib.request.Request(GRAFANA_URL, headers={"Authorization": f"Basic {auth}"})
    try:
        with urllib.request.urlopen(req, context=_CTX, timeout=15):
            findings.append("Grafana 'admin' accepts the factory password 'admin'")
    except urllib.error.HTTPError:
        pass
    return findings


def check_audit_log():
    token = _env.get("ZABBIX_API_TOKEN")
    if not token:
        return ["ZABBIX_API_TOKEN missing in .env -- audit log not checked"]
    rows = zbx("auditlog.get", {"output": ["auditid", "clock", "username", "ip", "action", "resourcetype", "resourcename"],
                                "filter": {"action": [0, 7], "resourcetype": [0, 25, 45]},
                                "time_from": int(time.time()) - AUDIT_WINDOW_S}, token)
    findings = []
    for r in rows:
        what = AUDIT_ALERTS.get((int(r["action"]), int(r["resourcetype"])))
        if what:
            findings.append(f"Zabbix {what}: '{r['resourcename']}' by {r['username']} from {r['ip'] or '?'} "
                            f"at {time.strftime('%d-%b %H:%M', time.localtime(int(r['clock'])))} [audit {r['auditid']}]")
    return findings


def check_global_scripts():
    out = subprocess.run(["docker", "exec", "zabbix-server", "printenv", "ZBX_ENABLEGLOBALSCRIPTS"],
                         capture_output=True, text=True).stdout.strip()
    return [] if out == "0" else [f"zabbix-server has global scripts enabled (ZBX_ENABLEGLOBALSCRIPTS='{out}')"]


def check_processes():
    findings = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
            cmd = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        path = exe.removesuffix(" (deleted)")
        deleted_suspicious = exe.endswith(" (deleted)") and SUSPICIOUS_EXE.match(path)
        if deleted_suspicious or MINER_CMDLINE.search(cmd):
            # the grep a cryptojacker runs to kill rival miners matches too; still worth an alert
            findings.append(f"Suspicious process pid {pid}: exe={exe} cmd={cmd[:120]}")
    return findings


def post_to_teams(findings):
    url = _env.get("TEAMS_WEBHOOK_URL", "")
    if not url:
        print("TEAMS_WEBHOOK_URL not set -- not posting")
        return
    body = [{"type": "TextBlock", "weight": "Bolder", "size": "Medium", "color": "Attention",
             "text": f"\U0001F6A8 Monitoring stack security alert ({len(findings)})"}]
    body += [{"type": "TextBlock", "wrap": True, "spacing": "Small", "text": f"- {f}"} for f in findings]
    # Same attachments envelope as customer-portal/api/send_team_report.py
    _post_json(url, {"type": "message", "attachments": [{
        "contentType": "application/vnd.microsoft.card.adaptive",
        "content": {"type": "AdaptiveCard", "version": "1.4",
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "body": body}}]})
    print("Posted to Teams")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-teams", action="store_true", help="print only, don't post or record state")
    args = ap.parse_args()

    findings = []
    for check in (check_default_passwords, check_audit_log, check_global_scripts, check_processes):
        try:
            findings += check()
        except Exception as e:  # one broken check must not hide the others
            findings.append(f"{check.__name__} could not run: {e}")

    try:
        state = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        state = {}
    now = time.time()
    fresh = []
    for f in findings:
        key = hashlib.sha1(re.sub(r"pid \d+", "pid", f).encode()).hexdigest()
        if now - state.get(key, 0) > REALERT_S:
            fresh.append(f)
            state[key] = now
    state = {k: v for k, v in state.items() if now - v < 7 * REALERT_S}

    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"{stamp} {len(findings)} finding(s), {len(fresh)} new" + "".join(f"\n  - {f}" for f in findings))
    if fresh and not args.no_teams:
        post_to_teams(fresh)
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(state))
    return 2 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
