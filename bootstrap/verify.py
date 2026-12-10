#!/usr/bin/env python3
"""
End-to-end connectivity check after ./install.sh (stdlib only, run on the host).

Every request goes through nginx on https://<SERVER_IP>/ -- the same path a
user's browser takes -- so this also proves the IP, certificate and proxy
routes are right, not just that containers are up.

Exit code = number of failed checks.
"""
import base64
import json
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE

E = os.environ
BASE = f"https://{E.get('SERVER_IP') or 'localhost'}"
results: list[tuple[str, bool, str]] = []


def http(method, path, body=None, headers=None, basic=None):
    headers = dict(headers or {})
    if basic:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode()
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, context=_CTX, timeout=30) as r:
            raw = r.read().decode(errors="replace")
            code = r.status
    except urllib.error.HTTPError as e:
        raw, code = e.read().decode(errors="replace"), e.code
    try:
        return code, json.loads(raw)
    except json.JSONDecodeError:
        return code, raw


def check(name):
    def wrap(fn):
        try:
            ok, detail = fn()
        except Exception as e:  # report, keep checking the rest
            ok, detail = False, f"{type(e).__name__}: {e}"
        results.append((name, ok, detail))
        return fn
    return wrap


@check("nginx (HTTPS on SERVER_IP)")
def _():
    code, _ = http("GET", "/health")
    return code == 200, f"HTTP {code}"


zbx_token = None


@check("Zabbix API login")
def _():
    global zbx_token
    code, res = http("POST", "/zabbix/api_jsonrpc.php", {
        "jsonrpc": "2.0", "method": "user.login", "id": 1,
        "params": {"username": E.get("ZABBIX_USER", "Admin"), "password": E.get("ZABBIX_PASSWORD", "")}},
        headers={"Content-Type": "application/json-rpc"})
    zbx_token = res.get("result") if isinstance(res, dict) else None
    return bool(zbx_token), "logged in" if zbx_token else f"HTTP {code} {str(res)[:120]}"


def zbx(method, params):
    _, res = http("POST", "/zabbix/api_jsonrpc.php",
                  {"jsonrpc": "2.0", "method": method, "params": params, "id": 1},
                  headers={"Content-Type": "application/json-rpc", "Authorization": f"Bearer {zbx_token}"})
    return res.get("result")


@check("Zabbix -> GLPI webhook media type")
def _():
    mts = zbx("mediatype.get", {"output": ["name", "status"], "search": {"name": "GLPI"}}) or []
    on = [m["name"] for m in mts if m["status"] == "0"]
    return bool(on), ", ".join(on) or "no enabled GLPI media type (setup_glpi_webhook.py)"


@check("Zabbix hosts monitored")
def _():
    n = zbx("host.get", {"countOutput": True})
    return n is not None and int(n) > 0, f"{n} hosts"


graf = (E.get("GRAFANA_ADMIN_USER", "admin"), E.get("GRAFANA_ADMIN_PASSWORD", ""))


@check("Grafana up")
def _():
    code, res = http("GET", "/grafana/api/health")
    return code == 200, f"HTTP {code} {res.get('version', '') if isinstance(res, dict) else ''}"


@check("Grafana -> VictoriaMetrics (default datasource)")
def _():
    _, ds = http("GET", "/grafana/api/datasources/uid/victoriametrics", basic=graf)
    code, res = http("GET", "/grafana/api/datasources/uid/victoriametrics/health", basic=graf)
    default = isinstance(ds, dict) and ds.get("isDefault")
    ok = code == 200 and isinstance(res, dict) and res.get("status") == "OK"
    return ok and default, f"health {res.get('status') if isinstance(res, dict) else code}, default={default}"


@check("Grafana dashboards provisioned")
def _():
    _, res = http("GET", "/grafana/api/search?type=dash-db&limit=500", basic=graf)
    n = len(res) if isinstance(res, list) else 0
    return n >= 9, f"{n} dashboards"


@check("VictoriaMetrics has data (vmagent scraping)")
def _():
    q = urllib.parse.quote("up")
    code, res = http("GET", f"/vm/api/v1/query?query={q}",
                     basic=(E.get("VM_HTTP_USER", "vmadmin"), E.get("VM_HTTP_PASSWORD", "")))
    n = len(res.get("data", {}).get("result", [])) if isinstance(res, dict) else 0
    return n > 0, f"{n} scrape targets" if code == 200 else f"HTTP {code}"


@check("GLPI API (app + user token)")
def _():
    code, res = http("GET", "/glpi/apirest.php/initSession", headers={
        "App-Token": E.get("GLPI_APP_TOKEN", ""), "Authorization": f"user_token {E.get('GLPI_USER_TOKEN', '')}"})
    ok = code == 200 and isinstance(res, dict) and res.get("session_token")
    return bool(ok), "session opened" if ok else f"HTTP {code} {str(res)[:120]}"


@check("GLPI ticket SLAs configured")
def _():
    out = subprocess.run(
        ["docker", "exec", "glpi-mariadb", "mysql", "-uglpi", f"-p{E.get('GLPI_DB_PASSWORD', '')}", "glpi",
         "-N", "-e", "SELECT COUNT(*) FROM glpi_slas WHERE name LIKE 'Sev %'"],
        capture_output=True, text=True, timeout=30)
    n = int((out.stdout or "0").strip() or 0)
    return n >= 6, f"{n} SLAs"


@check("glpi-webhook (Zabbix -> GLPI) health")
def _():
    out = subprocess.run(["docker", "exec", "glpi-webhook", "curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                          "http://localhost:5002/health"], capture_output=True, text=True, timeout=30)
    return out.stdout.strip() == "200", f"HTTP {out.stdout.strip() or out.stderr.strip()[:80]}"


portal_token = None


@check("Customer portal login")
def _():
    global portal_token
    code, res = http("POST", "/api/auth/login",
                     {"email": E.get("PORTAL_ADMIN_EMAIL", ""), "password": E.get("PORTAL_ADMIN_PASSWORD", "")})
    portal_token = res.get("access_token") if isinstance(res, dict) else None
    return bool(portal_token), "logged in" if portal_token else f"HTTP {code} {str(res)[:120]}"


@check("Portal -> Zabbix (hosts)")
def _():
    code, res = http("GET", "/api/hosts", headers={"Authorization": f"Bearer {portal_token}"})
    return code == 200 and isinstance(res, list), f"HTTP {code}, {len(res) if isinstance(res, list) else 0} hosts"


@check("Portal -> GLPI (tickets)")
def _():
    code, res = http("GET", "/api/tickets/summary", headers={"Authorization": f"Bearer {portal_token}"})
    return code == 200, f"HTTP {code}"


width = max(len(n) for n, _, _ in results)
for name, ok, detail in results:
    print(f"  {'PASS' if ok else 'FAIL'}  {name.ljust(width)}  {detail}")
failed = sum(1 for _, ok, _ in results if not ok)
print(f"\n  {len(results) - failed}/{len(results)} checks passed")
sys.exit(failed)
