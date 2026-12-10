#!/usr/bin/env python3
"""
Daily data-sanity check for the monitoring stack -- catches "the dashboard
shows a wrong number" problems before a customer does. Posts to Teams only
when something is wrong; prints a report either way. Exit 1 on findings.

Checks (each one found a real bug in the 2026-10-16 audit):
  1. Zabbix '%' items outside 0..100 (Windows "Disk utilization by idle
     time" went down to -142% because % Idle Time can exceed 100).
  2. Grafana's GLPI numbers vs the GLPI database: glpi_tickets_open was 0
     while 127 tickets were open (GLPI search API ignored 'notequals').
  3. Exporter freshness: newest zabbix_* / glpi_* sample per job.
  4. Last night's backup: present, recent, and every archive non-trivial
     (the VictoriaMetrics archive was 294 bytes of symlinks for weeks).

Run: python3 stack_data_sanity.py [--no-teams]
"""
import argparse
import glob
import json
import os
import pathlib
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ZABBIX_URL = "https://localhost/zabbix/api_jsonrpc.php"
STACK_DIR = pathlib.Path(__file__).resolve().parent.parent  # repo root (host-scripts/..)

# archive -> minimum plausible size in bytes
BACKUP_MIN_BYTES = {
    "zabbix_postgres_backup.sql.gz": 50 * 1024 * 1024,
    "glpi_mariadb_backup.sql.gz": 1024 * 1024,
    "victoriametrics_data.tar.gz": 1024 * 1024,
    "grafana_data.tar.gz": 100 * 1024,
}
BACKUP_MAX_AGE_H = 26
EXPORTER_MAX_AGE_S = 600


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


def zbx(method, params):
    req = urllib.request.Request(
        ZABBIX_URL, data=json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 1}).encode(),
        headers={"Content-Type": "application/json-rpc", "Authorization": f"Bearer {_env['ZABBIX_API_TOKEN']}"})
    with urllib.request.urlopen(req, context=_CTX, timeout=60) as r:
        res = json.loads(r.read().decode())
    if "error" in res:
        raise RuntimeError(f"Zabbix {method}: {res['error']}")
    return res["result"]


def container_ip(name):
    out = subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", name],
                         capture_output=True, text=True, check=True).stdout.split()
    return out[0]


def vm_query(expr):
    url = f"http://{container_ip('victoriametrics')}:8428/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read().decode())["data"]["result"]


def glpi_sql(sql):
    cmd = ('mariadb -uroot -p"${MARIADB_ROOT_PASSWORD:-$MYSQL_ROOT_PASSWORD}" -N -B '
           '"${MARIADB_DATABASE:-$MYSQL_DATABASE}" -e "$0"')
    return subprocess.run(["docker", "exec", "glpi-mariadb", "sh", "-c", cmd, sql],
                          capture_output=True, text=True, check=True).stdout.strip()


def check_percent_items():
    items = zbx("item.get", {"output": ["hostid", "name", "lastvalue"], "monitored": True,
                             "filter": {"units": "%", "state": "0", "value_type": ["0", "3"]},
                             "selectHosts": ["name"]})
    bad = []
    for i in items:
        try:
            v = float(i["lastvalue"])
        except ValueError:
            continue
        if v < -0.5 or v > 100.5:
            bad.append(f"{i['hosts'][0]['name']} | {i['name']} = {v:.1f}%")
    return [f"Zabbix % value out of range: {b}" for b in bad[:20]] + \
        ([f"... and {len(bad) - 20} more out-of-range % items"] if len(bad) > 20 else [])


def check_glpi_numbers():
    truth = int(glpi_sql("SELECT COUNT(*) FROM glpi_tickets WHERE is_deleted=0 AND status NOT IN (5,6)"))
    findings = []
    for expr in ("glpi_tickets_open", "sum(glpi_tickets_by_priority)", "sum(glpi_tickets_by_urgency)"):
        res = vm_query(expr)
        shown = int(float(res[0]["value"][1])) if res else None
        # a few tickets of drift is normal between the 30s export and now
        if shown is None or abs(shown - truth) > max(3, truth * 0.05):
            findings.append(f"Grafana '{expr}' = {shown}, GLPI DB has {truth} open tickets")
    return findings


def check_exporter_freshness():
    findings = []
    for metric in ("zabbix_system_cpu_util", "glpi_tickets_total"):
        res = vm_query(f"time() - max(timestamp({metric}))")
        age = float(res[0]["value"][1]) if res else None
        if age is None or age > EXPORTER_MAX_AGE_S:
            findings.append(f"Exporter stale: newest {metric} is {'missing' if age is None else f'{age / 60:.0f} min old'}")
    return findings


def check_backup():
    dirs = sorted(glob.glob("/root/zabbix-backup-*"))
    if not dirs:
        return ["No backup directory /root/zabbix-backup-* found"]
    latest = dirs[-1]
    findings = []
    age_h = (time.time() - os.path.getmtime(latest)) / 3600
    if age_h > BACKUP_MAX_AGE_H:
        findings.append(f"Latest backup {latest} is {age_h:.0f} h old")
    for name, min_bytes in BACKUP_MIN_BYTES.items():
        p = pathlib.Path(latest) / name
        size = p.stat().st_size if p.exists() else 0
        if size < min_bytes:
            findings.append(f"Backup {p.name} is {size} bytes (expected >= {min_bytes // 1024} KB) in {latest}")
    return findings


def post_to_teams(findings):
    url = _env.get("TEAMS_WEBHOOK_URL", "")
    if not url:
        print("TEAMS_WEBHOOK_URL not set -- not posting")
        return
    body = [{"type": "TextBlock", "weight": "Bolder", "size": "Medium",
             "text": f"⚠️ Monitoring data-sanity check: {len(findings)} issue(s)"}]
    body += [{"type": "TextBlock", "wrap": True, "spacing": "Small", "text": f"- {f}"} for f in findings]
    # Same attachments envelope as customer-portal/api/send_team_report.py
    card = {"type": "message", "attachments": [{
        "contentType": "application/vnd.microsoft.card.adaptive",
        "content": {"type": "AdaptiveCard", "version": "1.4",
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "body": body}}]}
    req = urllib.request.Request(url, data=json.dumps(card).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        print(f"Posted to Teams (HTTP {r.status})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-teams", action="store_true", help="print only")
    args = ap.parse_args()

    findings = []
    for check in (check_percent_items, check_glpi_numbers, check_exporter_freshness, check_backup):
        try:
            found = check()
        except Exception as e:  # one broken check must not hide the others
            found = [f"{check.__name__} could not run: {e}"]
        print(f"{check.__name__}: {'OK' if not found else f'{len(found)} issue(s)'}")
        findings += found

    for f in findings:
        print(f"  - {f}")
    if findings and not args.no_teams:
        post_to_teams(findings)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
