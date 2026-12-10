"""
Wazuh policies per agent group (admin only).

  GET  /api/wazuh/policies                    catalog + every group's saved selection
  POST /api/wazuh/policies/{group}/preview    agent.conf XML for a selection (no change)
  PUT  /api/wazuh/policies/{group}            save selection -> group agent.conf in Wazuh

Wazuh "centralized configuration": every group has one shared agent.conf that
the manager pushes to all agents in that group (agents reload it on their own).
The portal owns that file for the groups it manages: Save rebuilds it from the
ticked policies, Wazuh validates it (bad XML / options are refused and the old
file stays), and the portal stores the selection.

Agent built-in defaults (Windows Security/System/Application logs, Linux auth
& syslog, default FIM folders, SCA/CIS checks, software inventory for
vulnerability detection, rootcheck) live in each agent's own ossec.conf. A
group agent.conf adds to them; it can't switch them off, so the portal shows
them as "always on".
"""
import json
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth import get_admin_user
from database import get_db
from models import User, WazuhGroupPolicy
from routers.wazuh import GROUP_RE, _audit, wapi

router = APIRouter(prefix="/api/wazuh/policies", tags=["wazuh"])


def _lf(location: str, fmt: str = "eventchannel") -> str:
    return f"  <localfile>\n    <location>{location}</location>\n    <log_format>{fmt}</log_format>\n  </localfile>\n"


# Always-on agent defaults (shown read-only)
DEFAULTS = [
    {"os": "Windows", "title": "Windows Security, System & Application event logs",
     "desc": "Logons, failed logins, account lockouts, user/group changes, service installs (event IDs such as 4624/4625/4720/4732/4740/7045)."},
    {"os": "Windows", "title": "File & registry integrity (Windows defaults)",
     "desc": "Key Windows system files and autorun registry keys (Run/RunOnce, services) are checked every 12 h."},
    {"os": "Linux", "title": "Linux authentication & system logs",
     "desc": "SSH logins and failures, sudo, su, user add/delete (journald or /var/log/auth.log, /var/log/secure)."},
    {"os": "Linux", "title": "File integrity (Linux defaults)",
     "desc": "/etc, /usr/bin, /usr/sbin, /bin, /sbin, /boot checked every 12 h."},
    {"os": "Linux", "title": "Rootkit / anomaly check (rootcheck)", "desc": "Hidden processes, ports and known rootkit files."},
    {"os": "Both", "title": "Security configuration assessment (CIS benchmark)",
     "desc": "Hardening checks for the OS; results in Wazuh > Configuration Assessment."},
    {"os": "Both", "title": "Software inventory → vulnerability detection",
     "desc": "Installed packages/hotfixes are sent hourly; the manager matches them to known CVEs."},
]

# Toggleable policies.  os: Windows | Linux | Both.  xml goes inside <agent_config os=...>.
POLICIES = [
    # ── Windows logs
    {"id": "win_sysmon", "os": "Windows", "category": "Windows logs", "title": "Sysmon (process, network, file events)",
     "desc": "Process creation with command line, network connections, file/registry changes. Best visibility for malware and ransomware hunting.",
     "requires": "Sysmon must be installed on the machine (Microsoft Sysinternals).", "noise": "Medium",
     "xml": _lf("Microsoft-Windows-Sysmon/Operational")},
    {"id": "win_powershell", "os": "Windows", "category": "Windows logs", "title": "PowerShell activity",
     "desc": "PowerShell engine and script-block events (4103/4104) to catch suspicious or encoded commands.",
     "requires": "Script-block logging enabled by GPO for full command text (4104).", "noise": "Medium",
     "xml": _lf("Microsoft-Windows-PowerShell/Operational")},
    {"id": "win_defender", "os": "Windows", "category": "Windows logs", "title": "Microsoft Defender antivirus",
     "desc": "Malware detected / quarantined, real-time protection turned off, definition update failures.",
     "requires": "", "noise": "Low", "xml": _lf("Microsoft-Windows-Windows Defender/Operational")},
    {"id": "win_rdp", "os": "Windows", "category": "Windows logs", "title": "Remote Desktop (RDP) sessions",
     "desc": "RDP connection attempts, logons, disconnects and reconnects - who connected from where.",
     "requires": "", "noise": "Low",
     "xml": _lf("Microsoft-Windows-TerminalServices-RemoteConnectionManager/Operational")
            + _lf("Microsoft-Windows-TerminalServices-LocalSessionManager/Operational")},
    {"id": "win_tasks", "os": "Windows", "category": "Windows logs", "title": "Scheduled tasks",
     "desc": "New / changed scheduled tasks - a common persistence trick used by attackers.",
     "requires": "", "noise": "Low", "xml": _lf("Microsoft-Windows-TaskScheduler/Operational")},
    {"id": "win_usb", "os": "Windows", "category": "Windows logs", "title": "USB / removable device connections",
     "desc": "Pen drive and other USB device plug-in events.",
     "requires": "This Windows log is off by default - enable once per machine (as admin): "
                 "wevtutil sl Microsoft-Windows-DriverFrameworks-UserMode/Operational /e:true",
     "noise": "Low", "xml": _lf("Microsoft-Windows-DriverFrameworks-UserMode/Operational")},
    {"id": "win_firewall", "os": "Windows", "category": "Windows logs", "title": "Windows Firewall rule changes",
     "desc": "Firewall rules added/changed/deleted and firewall turned off.",
     "requires": "", "noise": "Low",
     "xml": _lf("Microsoft-Windows-Windows Firewall With Advanced Security/Firewall")},
    # ── Windows file integrity
    {"id": "win_fim_critical", "os": "Windows", "category": "File integrity", "title": "Real-time watch: startup folder & hosts file",
     "desc": "Instant alert when something is added to the all-users Startup folder or the hosts file is changed.",
     "requires": "", "noise": "Low",
     "xml": "  <syscheck>\n"
            "    <directories check_all=\"yes\" realtime=\"yes\">C:\\ProgramData\\Microsoft\\Windows\\Start Menu\\Programs\\StartUp</directories>\n"
            "    <directories check_all=\"yes\" realtime=\"yes\">C:\\Windows\\System32\\drivers\\etc</directories>\n"
            "  </syscheck>\n"},
    # ── Linux logs
    {"id": "lin_auditd", "os": "Linux", "category": "Linux logs", "title": "Linux audit log (auditd)",
     "desc": "Executed commands, privilege changes and file access recorded by auditd.",
     "requires": "auditd installed and running with audit rules.", "noise": "Medium",
     "xml": _lf("/var/log/audit/audit.log", "audit")},
    {"id": "lin_web", "os": "Linux", "category": "Linux logs", "title": "Web server logs (Nginx / Apache)",
     "desc": "Web attacks: SQL injection, path traversal, scanners, many 4xx/5xx from one IP.",
     "requires": "Only on servers running Nginx or Apache (missing files are skipped).", "noise": "Medium",
     "xml": _lf("/var/log/nginx/access.log", "apache") + _lf("/var/log/nginx/error.log", "apache")
            + _lf("/var/log/apache2/access.log", "apache") + _lf("/var/log/apache2/error.log", "apache")
            + _lf("/var/log/httpd/access_log", "apache") + _lf("/var/log/httpd/error_log", "apache")},
    # ── Linux file integrity
    {"id": "lin_fim_access", "os": "Linux", "category": "File integrity", "title": "Real-time watch: SSH & sudo config",
     "desc": "Instant alert on changes to /etc/ssh, /etc/sudoers, /etc/sudoers.d and root's SSH keys.",
     "requires": "", "noise": "Low",
     "xml": "  <syscheck>\n"
            "    <directories check_all=\"yes\" realtime=\"yes\">/etc/ssh,/etc/sudoers.d</directories>\n"
            "    <directories check_all=\"yes\" realtime=\"yes\">/etc/sudoers</directories>\n"
            "    <directories check_all=\"yes\" realtime=\"yes\">/root/.ssh</directories>\n"
            "  </syscheck>\n"},
    {"id": "lin_fim_web", "os": "Linux", "category": "File integrity", "title": "Real-time watch: website files (/var/www)",
     "desc": "Detect web shells / defacement - alert when website files are added or changed.",
     "requires": "Only useful on web servers.", "noise": "Medium (on every deployment)",
     "xml": "  <syscheck>\n    <directories check_all=\"yes\" realtime=\"yes\">/var/www</directories>\n  </syscheck>\n"},
    # ── Both
    {"id": "fim_hourly", "os": "Both", "category": "File integrity", "title": "Faster file-integrity scan (every 1 h instead of 12 h)",
     "desc": "Scheduled file-integrity scans run hourly so non-real-time changes are found sooner.",
     "requires": "", "noise": "Slightly more CPU/disk on the endpoint",
     "xml": "  <syscheck>\n    <frequency>3600</frequency>\n  </syscheck>\n"},
]
BY_ID = {p["id"]: p for p in POLICIES}


def build_agent_conf(group: str, selected: List[str], who: str) -> str:
    sel = [BY_ID[i] for i in selected if i in BY_ID]
    out = [f"<!-- Managed by the Monitoring Portal (Wazuh SIEM > Policies) for group '{group}'.\n"
           f"     Edits made here directly are overwritten on the next portal save. Last saved by {who}. -->\n",
           "<agent_config>\n  <!-- portal policies: " + (", ".join(p["id"] for p in sel) or "none") + " -->\n</agent_config>\n"]
    for os_ in ("Windows", "Linux"):
        parts = [p for p in sel if p["os"] in (os_, "Both")]
        if parts:
            out.append(f'\n<agent_config os="{os_}">\n' + "".join(
                f"  <!-- {p['title']} -->\n{p['xml']}" for p in parts) + "</agent_config>\n")
    return "".join(out)


class PolicyIn(BaseModel):
    selected: List[str] = []


def _check(group: str, selected: List[str]):
    if not GROUP_RE.match(group):
        raise HTTPException(400, "Invalid group name")
    bad = [i for i in selected if i not in BY_ID]
    if bad:
        raise HTTPException(400, f"Unknown policy: {', '.join(bad)}")


@router.get("")
async def list_policies(_: User = Depends(get_admin_user), db: AsyncSession = Depends(get_db)):
    groups = (await wapi("GET", "/groups", params={"limit": 500}))["data"]["affected_items"]
    saved = {p.group: p for p in (await db.execute(select(WazuhGroupPolicy))).scalars().all()}
    out = []
    for g in groups:
        p = saved.get(g["name"])
        out.append({"name": g["name"], "agents": g.get("count", 0),
                    "selected": json.loads(p.selected) if p else [],
                    "managed": bool(p), "updated_by": p.updated_by if p else None,
                    "updated_at": str(p.updated_at) if p and p.updated_at else None})
    public = [{k: v for k, v in p.items() if k != "xml"} for p in POLICIES]
    return {"policies": public, "defaults": DEFAULTS, "groups": out}


@router.post("/{group}/preview")
async def preview(group: str, data: PolicyIn, user: User = Depends(get_admin_user)):
    _check(group, data.selected)
    return {"xml": build_agent_conf(group, data.selected, user.email or "admin")}


@router.put("/{group}")
async def save(group: str, data: PolicyIn, request: Request, user: User = Depends(get_admin_user),
               db: AsyncSession = Depends(get_db)):
    _check(group, data.selected)
    selected = [i for i in BY_ID if i in set(data.selected)]          # stable order, no dups
    names = {g["name"] for g in (await wapi("GET", "/groups", params={"limit": 500}))["data"]["affected_items"]}
    if group not in names:
        await wapi("POST", "/groups", json={"group_id": group})
    xml = build_agent_conf(group, selected, user.email or "admin")
    # Wazuh validates XML and every option; on error nothing is changed.
    await wapi("PUT", f"/groups/{group}/configuration", content=xml.encode(),
               headers={"Content-Type": "application/xml"})
    row = (await db.execute(select(WazuhGroupPolicy).where(WazuhGroupPolicy.group == group))).scalar_one_or_none()
    if not row:
        row = WazuhGroupPolicy(group=group)
        db.add(row)
    row.selected = json.dumps(selected)
    row.updated_by = user.email or ""
    _audit(db, user, request, "wazuh_policy_save", f"group={group} policies={','.join(selected) or 'none'}")
    await db.commit()
    return {"group": group, "selected": selected, "message": "Saved. Agents in this group pick it up within a few minutes."}
