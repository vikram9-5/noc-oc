"""
Wazuh SIEM onboarding from the portal (admin only).

  GET    /api/wazuh/status                   manager reachable? agent summary
  GET    /api/wazuh/agents                   enrolled agents (servers / laptops)
  GET    /api/wazuh/groups                   agent groups
  POST   /api/wazuh/agents/script            build an install script for one endpoint
  DELETE /api/wazuh/agents/{agent_id}        remove an agent from Wazuh
  GET    /api/wazuh/network-devices          syslog devices + "logs seen" from the indexer
  POST   /api/wazuh/network-devices          add a firewall / switch / AP
  DELETE /api/wazuh/network-devices/{id}
  GET    /api/wazuh/network-devices/{id}/config   device-side syslog steps

How an endpoint gets "into Wazuh": the generated script installs the official
agent package and enrolls it with WAZUH_MANAGER + the enrollment password, so
the agent registers itself the moment it runs. The portal only pre-creates
the chosen group (enrollment fails on an unknown group).

Network devices are agentless: they send syslog to the manager (UDP 514).
Wazuh has no device registry for that, so the portal keeps the list and reads
the indexer for alerts whose `location` is the device IP.

Credentials (env): a dedicated Wazuh API user with the agents_admin role and
an indexer user with the read-only `readall` role -- never the Wazuh admin.
"""
import ipaddress
import os
import re
import time
from datetime import datetime, timezone
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth import get_admin_user
from database import get_db
from models import AuditLog, User, WazuhNetDevice

router = APIRouter(prefix="/api/wazuh", tags=["wazuh"])

API_URL = os.environ.get("WAZUH_API_URL", "https://wazuh.manager:55000").rstrip("/")
API_USER = os.environ.get("WAZUH_API_USER", "")
API_PASSWORD = os.environ.get("WAZUH_API_PASSWORD", "")
INDEXER_URL = os.environ.get("WAZUH_INDEXER_URL", "https://wazuh.indexer:9200").rstrip("/")
INDEXER_USER = os.environ.get("WAZUH_INDEXER_USER", "")
INDEXER_PASSWORD = os.environ.get("WAZUH_INDEXER_PASSWORD", "")
INDEXER_CA = os.environ.get("WAZUH_INDEXER_CA", "/data/wazuh-root-ca.pem")
MANAGER_ADDRESS = os.environ.get("WAZUH_MANAGER_ADDRESS", "")
ENROLL_PASSWORD = os.environ.get("WAZUH_ENROLL_PASSWORD", "")
AGENT_VERSION = os.environ.get("WAZUH_AGENT_VERSION", "4.14.11")
DASHBOARD_URL = os.environ.get("WAZUH_DASHBOARD_URL", "")

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
GROUP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

PKG = {
    "windows":     ("Windows (MSI, 32/64-bit)", f"https://packages.wazuh.com/4.x/windows/wazuh-agent-{AGENT_VERSION}-1.msi"),
    "deb-amd64":   ("Linux DEB amd64 (Ubuntu/Debian)", f"https://packages.wazuh.com/4.x/apt/pool/main/w/wazuh-agent/wazuh-agent_{AGENT_VERSION}-1_amd64.deb"),
    "deb-arm64":   ("Linux DEB arm64", f"https://packages.wazuh.com/4.x/apt/pool/main/w/wazuh-agent/wazuh-agent_{AGENT_VERSION}-1_arm64.deb"),
    "rpm-x86_64":  ("Linux RPM x86_64 (RHEL/Oracle/CentOS/Rocky)", f"https://packages.wazuh.com/4.x/yum/wazuh-agent-{AGENT_VERSION}-1.x86_64.rpm"),
    "rpm-aarch64": ("Linux RPM aarch64", f"https://packages.wazuh.com/4.x/yum/wazuh-agent-{AGENT_VERSION}-1.aarch64.rpm"),
}

# ── Wazuh API client (token cached ~14 min; Wazuh tokens live 15 min) ────────
_token: dict = {"value": None, "exp": 0.0}


def _configured() -> bool:
    return bool(API_USER and API_PASSWORD and MANAGER_ADDRESS and ENROLL_PASSWORD)


async def _token_value(client: httpx.AsyncClient, force: bool = False) -> str:
    if not force and _token["value"] and _token["exp"] > time.time():
        return _token["value"]
    r = await client.post(f"{API_URL}/security/user/authenticate", auth=(API_USER, API_PASSWORD))
    if r.status_code != 200:
        raise HTTPException(502, f"Wazuh API login failed ({r.status_code})")
    _token["value"] = r.json()["data"]["token"]
    _token["exp"] = time.time() + 840
    return _token["value"]


async def wapi(method: str, path: str, **kw) -> dict:
    if not _configured():
        raise HTTPException(503, "Wazuh integration is not configured")
    # The manager API uses its own auto-generated self-signed cert and is only
    # reachable on the internal docker network (monitoring-net).
    extra = kw.pop("headers", {}) or {}
    async with httpx.AsyncClient(verify=False, timeout=20) as client:
        for attempt in (0, 1):
            tok = await _token_value(client, force=attempt == 1)
            r = await client.request(method, f"{API_URL}{path}",
                                     headers={**extra, "Authorization": f"Bearer {tok}"}, **kw)
            if r.status_code == 401 and attempt == 0:
                continue
            break
    try:
        body = r.json()
    except Exception:
        body = {}
    if r.status_code >= 400:
        raise HTTPException(502, f"Wazuh API error {r.status_code}: {body.get('detail') or body.get('title') or r.text[:200]}")
    if body.get("error") not in (0, None):
        fails = (body.get("data") or {}).get("failed_items") or []
        msg = fails[0]["error"]["message"] if fails else body.get("message", "Wazuh API error")
        raise HTTPException(400, msg)
    return body


async def indexer_search(index: str, body: dict) -> dict:
    if not (INDEXER_USER and INDEXER_PASSWORD):
        return {}
    verify = INDEXER_CA if os.path.exists(INDEXER_CA) else False
    async with httpx.AsyncClient(verify=verify, timeout=20) as client:
        r = await client.post(f"{INDEXER_URL}/{index}/_search", json=body, auth=(INDEXER_USER, INDEXER_PASSWORD))
    if r.status_code != 200:
        return {}
    return r.json()


def _audit(db: AsyncSession, user: User, request: Request, action: str, detail: str):
    ip = request.client.host if request.client else None
    db.add(AuditLog(user_id=user.id, action=action, detail=detail[:1000], ip_address=ip))


# ── Status / agents / groups ─────────────────────────────────────────────────
@router.get("/status")
async def status(_: User = Depends(get_admin_user)):
    if not _configured():
        return {"configured": False}
    info = await wapi("GET", "/")
    summ = await wapi("GET", "/agents/summary/status")
    conn = summ["data"]["connection"]
    return {
        "configured": True,
        "manager_version": info["data"].get("api_version"),
        "manager_address": MANAGER_ADDRESS,
        "agent_version": AGENT_VERSION,
        "dashboard_url": DASHBOARD_URL,
        "agents": {k: conn.get(k, 0) for k in ("total", "active", "disconnected", "never_connected", "pending")},
        "ports": [{"port": "1514/tcp", "use": "agent events"}, {"port": "1515/tcp", "use": "agent enrollment"},
                  {"port": "514/udp", "use": "network device syslog"}],
    }


@router.get("/agents")
async def agents(_: User = Depends(get_admin_user)):
    body = await wapi("GET", "/agents", params={
        "limit": 500, "sort": "+name",
        "select": "id,name,ip,status,group,os.name,os.version,os.platform,version,lastKeepAlive,dateAdd",
    })
    out = []
    for a in body["data"]["affected_items"]:
        if a.get("id") == "000":           # the manager itself
            continue
        os_ = a.get("os") or {}
        out.append({
            "id": a["id"], "name": a.get("name"), "ip": a.get("ip"), "status": a.get("status"),
            "groups": a.get("group") or [], "os": " ".join(x for x in (os_.get("name"), os_.get("version")) if x) or os_.get("platform") or "",
            "version": (a.get("version") or "").replace("Wazuh ", ""),
            "last_seen": a.get("lastKeepAlive"), "added": a.get("dateAdd"),
        })
    return out


@router.get("/groups")
async def groups(_: User = Depends(get_admin_user)):
    body = await wapi("GET", "/groups", params={"limit": 500})
    return [{"name": g["name"], "count": g.get("count", 0)} for g in body["data"]["affected_items"]]


class ScriptIn(BaseModel):
    name: str
    os: str
    group: str = "default"


def _windows_script(name: str, group: str, url: str) -> str:
    m = MANAGER_ADDRESS
    return f"""# Wazuh agent install - {name}
# Run in PowerShell **as Administrator** on the Windows machine.
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# 1) Can this machine reach the Wazuh manager? (needs TCP 1514 + 1515)
foreach ($p in 1514, 1515) {{
  if (-not (Test-NetConnection -ComputerName "{m}" -Port $p -InformationLevel Quiet -WarningAction SilentlyContinue)) {{
    Write-Warning "Port $p to {m} is blocked - ask the network team to open it, then run this again."; exit 1
  }}
}}

# 2) Download the official agent ({AGENT_VERSION})
$msi = Join-Path $env:TEMP "wazuh-agent-{AGENT_VERSION}-1.msi"
Invoke-WebRequest -Uri "{url}" -OutFile $msi -UseBasicParsing

# 3) Install + enroll (registers itself in Wazuh as "{name}", group "{group}")
Start-Process msiexec.exe -Wait -ArgumentList "/i `"$msi`" /q WAZUH_MANAGER=`"{m}`" WAZUH_AGENT_NAME=`"{name}`" WAZUH_AGENT_GROUP=`"{group}`" WAZUH_REGISTRATION_PASSWORD=`"{ENROLL_PASSWORD}`""

# 4) Start and check
Start-Service WazuhSvc
Start-Sleep -Seconds 5
Get-Service WazuhSvc
Remove-Item $msi -ErrorAction SilentlyContinue
Write-Host "Done. The agent should show as 'active' in the portal within a minute."
"""


def _linux_script(name: str, group: str, url: str, kind: str) -> str:
    m = MANAGER_ADDRESS
    fname = url.rsplit("/", 1)[1]
    install = (f'WAZUH_MANAGER="{m}" WAZUH_AGENT_NAME="{name}" WAZUH_AGENT_GROUP="{group}" '
               f'WAZUH_REGISTRATION_PASSWORD="{ENROLL_PASSWORD}" ')
    install += f"dpkg -i ./{fname}" if kind == "deb" else f"rpm -ihv ./{fname}"
    return f"""#!/bin/bash
# Wazuh agent install - {name}
# Run as root on the Linux server:   sudo bash wazuh-install-{name}.sh
set -euo pipefail
[ "$(id -u)" -eq 0 ] || {{ echo "Run as root (sudo bash $0)"; exit 1; }}

# 1) Can this server reach the Wazuh manager? (needs TCP 1514 + 1515)
for p in 1514 1515; do
  if ! timeout 5 bash -c "</dev/tcp/{m}/$p" 2>/dev/null; then
    echo "Port $p to {m} is blocked - ask the network team to open it, then run this again."; exit 1
  fi
done

if systemctl list-unit-files 2>/dev/null | grep -q '^wazuh-agent'; then
  echo "A Wazuh agent is already installed here - remove it first if you want to re-enroll."; exit 1
fi

# 2) Download the official agent ({AGENT_VERSION})
cd /tmp
curl -fsSLo {fname} "{url}"

# 3) Install + enroll (registers itself in Wazuh as "{name}", group "{group}")
{install}

# 4) Start and check
systemctl daemon-reload
systemctl enable --now wazuh-agent
sleep 5
systemctl --no-pager --lines=0 status wazuh-agent
rm -f /tmp/{fname}
echo "Done. The agent should show as 'active' in the portal within a minute."
"""


@router.post("/agents/script")
async def agent_script(data: ScriptIn, request: Request, user: User = Depends(get_admin_user),
                       db: AsyncSession = Depends(get_db)):
    name, group = data.name.strip(), (data.group or "default").strip()
    if not NAME_RE.match(name):
        raise HTTPException(400, "Name: letters, numbers, dot, dash, underscore only (max 64), no spaces")
    if not GROUP_RE.match(group):
        raise HTTPException(400, "Group: letters, numbers, dot, dash, underscore only (max 64)")
    if data.os not in PKG:
        raise HTTPException(400, "Unknown OS / package type")

    existing = await wapi("GET", "/agents", params={"name": name, "select": "id,name,status"})
    if existing["data"]["affected_items"]:
        a = existing["data"]["affected_items"][0]
        raise HTTPException(409, f"An agent named '{name}' already exists in Wazuh (ID {a['id']}, {a['status']}). "
                                 "Pick another name or remove the old one first.")

    have = {g["name"] for g in (await wapi("GET", "/groups", params={"limit": 500}))["data"]["affected_items"]}
    created_group = False
    if group not in have:
        await wapi("POST", "/groups", json={"group_id": group})
        created_group = True

    label, url = PKG[data.os]
    if data.os == "windows":
        script, filename, run = _windows_script(name, group, url), f"wazuh-install-{name}.ps1", \
            f"Right-click PowerShell > Run as Administrator, then:  powershell -ExecutionPolicy Bypass -File .\\wazuh-install-{name}.ps1"
    else:
        script, filename, run = _linux_script(name, group, url, data.os.split("-")[0]), f"wazuh-install-{name}.sh", \
            f"sudo bash wazuh-install-{name}.sh"

    _audit(db, user, request, "wazuh_agent_script",
           f"name={name} os={data.os} group={group}{' (group created)' if created_group else ''}")
    await db.commit()
    return {"name": name, "group": group, "group_created": created_group, "package": label,
            "filename": filename, "run": run, "script": script}


@router.delete("/agents/{agent_id}")
async def delete_agent(agent_id: str, request: Request, user: User = Depends(get_admin_user),
                       db: AsyncSession = Depends(get_db)):
    if not re.fullmatch(r"\d{3,6}", agent_id) or agent_id == "000":
        raise HTTPException(400, "Invalid agent id")
    await wapi("DELETE", "/agents", params={"agents_list": agent_id, "status": "all", "older_than": "0s"})
    _audit(db, user, request, "wazuh_agent_delete", f"agent_id={agent_id}")
    await db.commit()
    return {"deleted": agent_id}


# ── Network devices (syslog) ─────────────────────────────────────────────────
VENDORS = {
    "sophos_xgs": "Sophos Firewall (XG / XGS)",
    "fortigate": "Fortinet FortiGate",
    "cisco_sg": "Cisco SG/CBS small-business switch",
    "cisco_ios": "Cisco IOS / IOS-XE switch or router",
    "sophos_cs": "Sophos CS switch",
    "mikrotik": "MikroTik RouterOS",
    "generic": "Other (generic syslog)",
}
KINDS = ["Firewall", "Switch", "Access Point", "Router", "Other"]


def _vendor_steps(vendor: str, name: str) -> dict:
    m = MANAGER_ADDRESS
    common_test = ("Test: log out of the device's web page and try ONE wrong password, "
                   "then check this page - 'Last log' should update within a minute.")
    if vendor == "sophos_xgs":
        steps = [
            "Log in to the firewall admin console.",
            "Go to System services > Log settings > Syslog servers > Add.",
            f"Name: Wazuh · IP address: {m} · Port: 514 · Secure log transmission: Off · Facility: DAEMON · "
            "Severity: Information · Format: Device standard. Save.",
            "In the log table below, tick ONLY for the Wazuh column: Firewall > Denied/Dropped (NOT Allowed - too much volume), "
            "IPS, ATP, Anti-Virus/Malware, Authentication (Firewall, VPN, Admin), Admin events, System events. Apply.",
        ]
        cli = ""
    elif vendor == "fortigate":
        steps = ["Open the FortiGate CLI (console or SSH) and paste the commands below."]
        cli = f"""config log syslogd setting
    set status enable
    set server "{m}"
    set port 514
    set mode udp
end
config log syslogd filter
    set severity information
end"""
    elif vendor == "cisco_sg":
        steps = [
            "Web UI: switch display mode to Advanced.",
            f"Administration > System Log > Remote Log Servers > Add: Log Server IP {m}, UDP Port 514, "
            "Facility Local 7, Description Wazuh, Minimum Severity Informational. Apply.",
            "Click the blinking Save icon (copy running-config to startup-config).",
            "Or use the CLI commands below.",
        ]
        cli = f"""configure terminal
logging host {m} port 514 severity informational description Wazuh
end
write memory"""
    elif vendor == "cisco_ios":
        steps = ["Open the CLI (SSH/console) and paste the commands below."]
        cli = f"""configure terminal
logging host {m}
logging trap informational
service timestamps log datetime msec localtime
end
write memory"""
    elif vendor == "sophos_cs":
        steps = [
            "Log in to the switch web UI.",
            "Open the Logging / Syslog / Remote Logging section (name varies by firmware).",
            f"Add remote server {m}, port 514, UDP, severity Informational, status Enabled. Apply and Save.",
        ]
        cli = ""
    elif vendor == "mikrotik":
        steps = ["Open the RouterOS terminal (Winbox > New Terminal) and paste the commands below."]
        cli = f"""/system logging action add name=wazuh target=remote remote={m} remote-port=514
/system logging add topics=info action=wazuh
/system logging add topics=warning action=wazuh
/system logging add topics=error action=wazuh
/system logging add topics=critical action=wazuh"""
    else:
        steps = [
            "Find the device's Syslog / Remote logging setting.",
            f"Server {m}, port 514, protocol UDP, level Informational (or Notice). Save.",
        ]
        cli = ""
    return {"vendor": VENDORS.get(vendor, vendor), "server": m, "port": "514/udp",
            "steps": steps, "cli": cli, "test": common_test,
            "note": f"Wazuh accepts syslog only from private IPs (10.x, 172.16-31.x, 192.168.x). "
                    f"UDP 514 from this device to {m} must be open on the network/firewall path."}


class NetDeviceIn(BaseModel):
    name: str
    ip: str
    kind: str = "Other"
    vendor: str = "generic"
    site: Optional[str] = ""


def _dev_out(d: WazuhNetDevice, stats: dict) -> dict:
    s = stats.get(d.ip, {})
    return {"id": d.id, "name": d.name, "ip": d.ip, "kind": d.kind, "vendor": d.vendor,
            "vendor_label": VENDORS.get(d.vendor, d.vendor), "site": d.site or "",
            "added_by": d.added_by, "created_at": str(d.created_at) if d.created_at else None,
            "alerts_24h": s.get("count", 0), "last_log": s.get("last")}


async def _device_stats(ips: list) -> dict:
    if not ips:
        return {}
    res = await indexer_search("wazuh-alerts-*", {
        "size": 0,
        "query": {"bool": {"filter": [{"terms": {"location": ips}},
                                      {"range": {"timestamp": {"gte": "now-7d"}}}]}},
        "aggs": {"by_loc": {"terms": {"field": "location", "size": len(ips)},
                            "aggs": {"last": {"max": {"field": "timestamp"}},
                                     "day": {"filter": {"range": {"timestamp": {"gte": "now-24h"}}}}}}},
    })
    out = {}
    for b in (((res.get("aggregations") or {}).get("by_loc") or {}).get("buckets") or []):
        out[b["key"]] = {"count": b["day"]["doc_count"], "last": b["last"].get("value_as_string")}
    return out


@router.get("/network-devices")
async def list_devices(_: User = Depends(get_admin_user), db: AsyncSession = Depends(get_db)):
    devs = (await db.execute(select(WazuhNetDevice).order_by(WazuhNetDevice.name))).scalars().all()
    stats = await _device_stats([d.ip for d in devs])
    return {"devices": [_dev_out(d, stats) for d in devs], "vendors": VENDORS, "kinds": KINDS}


@router.post("/network-devices")
async def add_device(data: NetDeviceIn, request: Request, user: User = Depends(get_admin_user),
                     db: AsyncSession = Depends(get_db)):
    name = data.name.strip()
    if not (1 <= len(name) <= 100):
        raise HTTPException(400, "Name is required (max 100 chars)")
    try:
        ip = ipaddress.ip_address(data.ip.strip())
    except ValueError:
        raise HTTPException(400, "Enter a valid IP address")
    if not ip.is_private or ip.version != 4:
        raise HTTPException(400, "Use the device's private IPv4 address (Wazuh only accepts syslog from 10.x / 172.16-31.x / 192.168.x)")
    if data.vendor not in VENDORS:
        raise HTTPException(400, "Unknown vendor")
    kind = data.kind if data.kind in KINDS else "Other"
    dup = (await db.execute(select(WazuhNetDevice).where(WazuhNetDevice.ip == str(ip)))).scalar_one_or_none()
    if dup:
        raise HTTPException(409, f"{ip} is already added as '{dup.name}'")
    d = WazuhNetDevice(name=name, ip=str(ip), kind=kind, vendor=data.vendor,
                       site=(data.site or "").strip()[:100], added_by=user.email or "")
    db.add(d)
    _audit(db, user, request, "wazuh_netdevice_add", f"{name} {ip} {data.vendor}")
    await db.commit()
    await db.refresh(d)
    return {"device": _dev_out(d, {}), "config": _vendor_steps(d.vendor, d.name)}


@router.get("/network-devices/{dev_id}/config")
async def device_config(dev_id: int, _: User = Depends(get_admin_user), db: AsyncSession = Depends(get_db)):
    d = await db.get(WazuhNetDevice, dev_id)
    if not d:
        raise HTTPException(404, "Device not found")
    return {"device": _dev_out(d, await _device_stats([d.ip])), "config": _vendor_steps(d.vendor, d.name)}


@router.delete("/network-devices/{dev_id}")
async def delete_device(dev_id: int, request: Request, user: User = Depends(get_admin_user),
                        db: AsyncSession = Depends(get_db)):
    d = await db.get(WazuhNetDevice, dev_id)
    if not d:
        raise HTTPException(404, "Device not found")
    _audit(db, user, request, "wazuh_netdevice_delete", f"{d.name} {d.ip}")
    await db.delete(d)
    await db.commit()
    return {"deleted": dev_id}
