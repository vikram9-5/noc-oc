"""Patch & Scripts (admin only): push library scripts to Sysnet Central (MeshCentral) agents.

Auth: a MeshCentral login token of the limited service account `portal-automation`
(device-group rights: remote control + agent console + remote command; no terminal/files/registry tabs).
The token file is mounted read-only and never returned by any endpoint.
Every run is stored (patch_runs/patch_results) and there is no delete endpoint: that is the audit trail.
"""
import asyncio
import base64
import hashlib
import json
import os
import re
from datetime import datetime, timedelta

import websockets
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import Integer, String, Text, DateTime, ForeignKey, select, func as sqlfunc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func
from typing import Optional

from auth import get_admin_user
from database import Base, get_db, AsyncSessionLocal
from models import User, AuditLog
from security import sec_event, UserMFA

router = APIRouter(prefix="/api/patch", tags=["patch"])

MESH_URL = os.environ.get("MESH_CONTROL_URL", "ws://meshcentral:4430/mesh/control.ashx")
MESH_TOKEN_FILE = os.environ.get("MESH_TOKEN_FILE", "/run/secrets/mesh-token.json")
MAX_DEVICES = 50
CONFIRM_ABOVE = 5
CONCURRENCY = 10
OUTPUT_CAP = 64 * 1024
APPROVER_MIN_ACCOUNT_AGE_H = 24
OUTPUT_RETENTION_DAYS = int(os.environ.get("PATCH_OUTPUT_RETENTION_DAYS", "180"))


# ---------------------------------------------------------------- models
class PatchScript(Base):
    __tablename__ = "patch_scripts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(60), unique=True)
    name: Mapped[str] = mapped_column(String(150))
    description: Mapped[str] = mapped_column(Text, default="")
    platform: Mapped[str] = mapped_column(String(10))          # windows | linux | macos
    category: Mapped[str] = mapped_column(String(30))          # scan | patch | apps | reboot | inventory | maintenance
    risk: Mapped[str] = mapped_column(String(10))              # low | medium | high
    body: Mapped[str] = mapped_column(Text)
    timeout_s: Mapped[int] = mapped_column(Integer, default=900)
    version: Mapped[int] = mapped_column(Integer, default=1)
    sha256: Mapped[str] = mapped_column(String(64))
    builtin: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    updated_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class PatchScriptVersion(Base):
    __tablename__ = "patch_script_versions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    script_id: Mapped[int] = mapped_column(Integer, ForeignKey("patch_scripts.id"))
    version: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    changed_by: Mapped[str] = mapped_column(String(200))
    changed_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now())
    status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)        # pending | approved | rejected
    approved_by: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    approved_at: Mapped[Optional[DateTime]] = mapped_column(DateTime, nullable=True)
    review_comment: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)


class PatchApprover(Base):
    __tablename__ = "patch_approvers"
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), primary_key=True)
    granted_by: Mapped[str] = mapped_column(String(200))
    granted_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now())


class PatchRun(Base):
    __tablename__ = "patch_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    script_id: Mapped[int] = mapped_column(Integer, ForeignKey("patch_scripts.id"))
    script_name: Mapped[str] = mapped_column(String(150))
    script_version: Mapped[int] = mapped_column(Integer)
    script_sha256: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[str] = mapped_column(String(200))
    ip_address: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    device_count: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now())
    approved_by: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    approved_at: Mapped[Optional[DateTime]] = mapped_column(DateTime, nullable=True)
    cancelled_by: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    cancelled_at: Mapped[Optional[DateTime]] = mapped_column(DateTime, nullable=True)


class PatchResult(Base):
    __tablename__ = "patch_results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(Integer, ForeignKey("patch_runs.id"), index=True)
    node_id: Mapped[str] = mapped_column(String(200), index=True)
    node_name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20))            # queued|running|success|failed|offline|denied|timeout|interrupted|cancelled|unknown
    missing_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    reboot_required: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    output: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[Optional[DateTime]] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[Optional[DateTime]] = mapped_column(DateTime, nullable=True)
    exit_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    run_as: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


# ---------------------------------------------------------------- built-in library
_WU_SEARCH = "$s=New-Object -ComObject Microsoft.Update.Session;$r=$s.CreateUpdateSearcher().Search(\"IsInstalled=0 and IsHidden=0 and Type='Software'\");"
_WU_INSTALL = (
    "if($u.Count -eq 0){'MISSING_COUNT=0';'Nothing to install';'REBOOT_REQUIRED=False';return};"
    "$c=New-Object -ComObject Microsoft.Update.UpdateColl;foreach($x in $u){if(-not $x.EulaAccepted){$x.AcceptEula()};[void]$c.Add($x)};"
    "\"Installing $($c.Count) update(s)...\";$d=$s.CreateUpdateDownloader();$d.Updates=$c;[void]$d.Download();"
    "$i=$s.CreateUpdateInstaller();$i.Updates=$c;$res=$i.Install();"
    "for($k=0;$k -lt $c.Count;$k++){$rc=$res.GetUpdateResult($k).ResultCode;$t=@{2='OK';3='OK(with errors)';4='FAILED';5='ABORTED'}[$rc];\"[$t] $($c.Item($k).Title)\"};"
    "$left=$s.CreateUpdateSearcher().Search(\"IsInstalled=0 and IsHidden=0 and Type='Software'\").Updates.Count;"
    "\"MISSING_COUNT=$left\";\"REBOOT_REQUIRED=$($res.RebootRequired)\";if($res.ResultCode -ge 4){exit 1}"
)
_WINGET = ("$w=(Resolve-Path \"$env:ProgramFiles\\WindowsApps\\Microsoft.DesktopAppInstaller_*_x64__8wekyb3d8bbwe\\winget.exe\" -ErrorAction SilentlyContinue | Select-Object -Last 1).Path;"
           "if(-not $w){'winget not found on this device';exit 1};")

_REBOOT_CHECK = ("$rk=@('HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Component Based Servicing\\RebootPending','HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\WindowsUpdate\\Auto Update\\RebootRequired');"
                 "$rp=($rk | Where-Object { Test-Path $_ }).Count -gt 0;$rf=$null -ne (Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Session Manager' -Name PendingFileRenameOperations -ErrorAction SilentlyContinue);"
                 "\"REBOOT_REQUIRED=$($rp -or $rf)\";")

BUILTIN = [
    dict(key="win-scan", name="Windows Update - scan only", platform="windows", category="scan", risk="low", timeout_s=1200,
         description="Lists missing Windows updates (KB + title). Makes no changes.",
         body=_WU_SEARCH + "\"MISSING_COUNT=$($r.Updates.Count)\";foreach($x in $r.Updates){\"KB$($x.KBArticleIDs -join ',KB') | $($x.Title)\"};" + _REBOOT_CHECK),
    dict(key="win-install-all", name="Windows Update - install all (no drivers, no reboot)", platform="windows", category="patch", risk="high", timeout_s=3600,
         description="Downloads and installs every missing software update. Does NOT reboot; check REBOOT_REQUIRED.",
         body=_WU_SEARCH + "$u=@($r.Updates);" + _WU_INSTALL),
    dict(key="win-install-security", name="Windows Update - security/critical only (no reboot)", platform="windows", category="patch", risk="high", timeout_s=3600,
         description="Installs only updates in the Security Updates / Critical Updates categories. Does NOT reboot.",
         body=_WU_SEARCH + "$u=@($r.Updates | Where-Object { $_.Categories | Where-Object { $_.Name -match 'Security|Critical' } });" + _WU_INSTALL),
    dict(key="win-winget-upgrade", name="Third-party apps - winget upgrade all", platform="windows", category="apps", risk="high", timeout_s=3600,
         description="Upgrades installed apps known to winget (Chrome, 7-Zip, etc.) silently.",
         body=_WINGET + "& $w upgrade --all --silent --accept-source-agreements --accept-package-agreements --disable-interactivity"),
    dict(key="win-winget-list", name="Third-party apps - list available upgrades", platform="windows", category="scan", risk="low", timeout_s=600,
         description="Shows which apps have a newer version in winget. Makes no changes.",
         body=_WINGET + "& $w upgrade --accept-source-agreements --disable-interactivity"),
    dict(key="win-pending-reboot", name="Pending reboot check", platform="windows", category="scan", risk="low", timeout_s=120,
         description="Reports whether Windows is waiting for a restart.",
         body=_REBOOT_CHECK + "\"Last boot: $((Get-CimInstance Win32_OperatingSystem).LastBootUpTime)\""),
    dict(key="win-reboot", name="Reboot (5-minute warning)", platform="windows", category="reboot", risk="high", timeout_s=60,
         description="Schedules a restart in 5 minutes with a message to the logged-in user. Use only in a maintenance window.",
         body="shutdown.exe /r /t 300 /c \"Sysnet IT: this computer will restart in 5 minutes to finish updates. Please save your work.\";'Restart scheduled in 5 minutes'"),
    dict(key="win-software-inventory", name="Software inventory", platform="windows", category="inventory", risk="low", timeout_s=300,
         description="Lists installed programs (name, version, publisher).",
         body="$p='HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*','HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*';"
              "Get-ItemProperty $p -ErrorAction SilentlyContinue | Where-Object DisplayName | Sort-Object DisplayName -Unique | ForEach-Object { \"$($_.DisplayName) | $($_.DisplayVersion) | $($_.Publisher)\" }"),
    dict(key="win-temp-cleanup", name="Temp cleanup (files older than 7 days)", platform="windows", category="maintenance", risk="medium", timeout_s=900,
         description="Deletes files older than 7 days from C:\\Windows\\Temp and reports space freed.",
         body="$t=\"$env:windir\\Temp\";$f=Get-ChildItem $t -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object LastWriteTime -lt (Get-Date).AddDays(-7);"
              "$sz=($f | Measure-Object Length -Sum).Sum;$f | Remove-Item -Force -ErrorAction SilentlyContinue;\"Removed $($f.Count) files, about $([math]::Round($sz/1MB,1)) MB\""),
    dict(key="linux-scan", name="Linux - apt scan only", platform="linux", category="scan", risk="low", timeout_s=900,
         description="apt-get update and list upgradable packages. Makes no package changes.",
         body="apt-get update -qq >/dev/null 2>&1; L=$(apt list --upgradable 2>/dev/null | tail -n +2); echo \"MISSING_COUNT=$(printf '%s' \"$L\" | grep -c .)\"; printf '%s\\n' \"$L\"; [ -f /var/run/reboot-required ] && echo REBOOT_REQUIRED=True || echo REBOOT_REQUIRED=False"),
    dict(key="linux-upgrade", name="Linux - apt upgrade (no reboot)", platform="linux", category="patch", risk="high", timeout_s=3600,
         description="Non-interactive apt-get upgrade. Does not reboot.",
         body="export DEBIAN_FRONTEND=noninteractive; apt-get update -qq && apt-get -y -o Dpkg::Options::=--force-confold upgrade; RC=$?; echo \"MISSING_COUNT=$(apt list --upgradable 2>/dev/null | tail -n +2 | grep -c .)\"; [ -f /var/run/reboot-required ] && echo REBOOT_REQUIRED=True || echo REBOOT_REQUIRED=False; exit $RC"),
    dict(key="mac-scan", name="macOS - softwareupdate scan only", platform="macos", category="scan", risk="low", timeout_s=900,
         description="Lists available macOS / Apple updates. Makes no changes.",
         body="L=$(softwareupdate -l 2>&1); echo \"$L\"; echo \"MISSING_COUNT=$(printf '%s' \"$L\" | grep -c '^\\* Label:')\"; printf '%s' \"$L\" | grep -qi 'restart' && echo REBOOT_REQUIRED=True || echo REBOOT_REQUIRED=False"),
    dict(key="mac-install", name="macOS - install all updates (no restart)", platform="macos", category="patch", risk="high", timeout_s=3600,
         description="Runs softwareupdate -i -a. Does NOT restart; updates that need a restart finish on the next reboot.",
         body="softwareupdate -i -a 2>&1; RC=$?; L=$(softwareupdate -l 2>&1); echo \"MISSING_COUNT=$(printf '%s' \"$L\" | grep -c '^\\* Label:')\"; printf '%s' \"$L\" | grep -qi 'restart' && echo REBOOT_REQUIRED=True || echo REBOOT_REQUIRED=False; exit $RC"),
    dict(key="mac-software-inventory", name="macOS - software inventory", platform="macos", category="inventory", risk="low", timeout_s=300,
         description="Lists installed applications with versions.",
         body="for a in /Applications/*.app; do v=$(defaults read \"$a/Contents/Info\" CFBundleShortVersionString 2>/dev/null); echo \"$(basename \"$a\" .app) | $v\"; done"),
]


def _sha(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()


async def _seed(db: AsyncSession):
    have = {s.key: s for s in (await db.execute(select(PatchScript))).scalars()}
    for b in BUILTIN:
        s = have.get(b["key"])
        if s is None:
            s = PatchScript(**b, sha256=_sha(b["body"]), builtin=1, version=1, updated_by="built-in")
            db.add(s)
            await db.flush()
            db.add(PatchScriptVersion(script_id=s.id, version=1, body=b["body"], sha256=s.sha256, changed_by="built-in",
                                      **_builtin_approval(b["risk"])))
        elif s.builtin and s.sha256 != _sha(b["body"]):
            s.version += 1
            for k in ("name", "description", "platform", "category", "risk", "body", "timeout_s"):
                setattr(s, k, b[k])
            s.sha256, s.updated_by = _sha(b["body"]), "built-in"
            db.add(PatchScriptVersion(script_id=s.id, version=s.version, body=s.body, sha256=s.sha256, changed_by="built-in",
                                      **_builtin_approval(b["risk"])))
    await db.commit()


def _builtin_approval(risk: str) -> dict:
    if risk == "low":
        return {"status": "approved", "approved_by": "built-in (low risk, read-only)", "approved_at": datetime.now()}
    return {"status": "pending"}


_MIGRATIONS = {
    "patch_script_versions": [("status", "VARCHAR(20)"), ("approved_by", "VARCHAR(200)"), ("approved_at", "DATETIME"),
                              ("review_comment", "VARCHAR(500)")],
    "patch_runs": [("approved_by", "VARCHAR(200)"), ("approved_at", "DATETIME"),
                   ("cancelled_by", "VARCHAR(200)"), ("cancelled_at", "DATETIME")],
    "patch_results": [("exit_code", "INTEGER"), ("run_as", "VARCHAR(100)"), ("duration_ms", "INTEGER")],
}

_seeded = False


async def _migrate(db: AsyncSession):
    conn = await db.connection()
    for table, cols in _MIGRATIONS.items():
        have = {r[1] for r in (await conn.exec_driver_sql(f"PRAGMA table_info({table})")).fetchall()}
        for c, t in cols:
            if c not in have:
                await conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {c} {t}")
    # versions created before the approval workflow: built-in low risk -> approved, everything else pending
    await conn.exec_driver_sql(
        "UPDATE patch_script_versions SET status='approved', approved_by='built-in (low risk, read-only)', approved_at=CURRENT_TIMESTAMP "
        "WHERE status IS NULL AND changed_by='built-in' AND script_id IN (SELECT id FROM patch_scripts WHERE builtin=1 AND risk='low')")
    await conn.exec_driver_sql("UPDATE patch_script_versions SET status='pending' WHERE status IS NULL")
    await db.commit()


async def _ensure(db: AsyncSession):
    global _seeded
    if not _seeded:
        await _migrate(db)
        await _seed(db)
        _seeded = True


async def _current_version(db: AsyncSession, s: PatchScript) -> Optional[PatchScriptVersion]:
    return (await db.execute(select(PatchScriptVersion).where(PatchScriptVersion.script_id == s.id,
                                                              PatchScriptVersion.version == s.version)
                             .order_by(PatchScriptVersion.id.desc()).limit(1))).scalar_one_or_none()


async def _is_approver(db: AsyncSession, user: User) -> bool:
    return (await db.get(PatchApprover, user.id)) is not None


def get_patch_user(request: Request, user: User = Depends(get_admin_user)) -> User:
    """Patch & Scripts needs an admin whose current session was opened with MFA."""
    if not getattr(request.state, "mfa", False):
        raise HTTPException(403, "MFA_REQUIRED_FOR_PATCH")
    return user


# ---------------------------------------------------------------- MeshCentral client
def _auth_header() -> str:
    try:
        with open(MESH_TOKEN_FILE) as f:
            t = json.load(f)
    except Exception:
        raise HTTPException(503, "Sysnet Central automation token is not configured")
    return base64.b64encode(t["tokenUser"].encode()).decode() + "," + base64.b64encode(t["tokenPass"].encode()).decode()


async def _mesh(send: dict, want: str, timeout: float):
    """Open a control.ashx session, send one command, return the first message whose action == want."""
    async with websockets.connect(MESH_URL, additional_headers={"x-meshauth": _auth_header()},
                                  open_timeout=15, ping_interval=20, ping_timeout=60, max_size=8 * 1024 * 1024) as ws:
        await ws.send(json.dumps(send))
        async def _wait():
            while True:
                m = json.loads(await ws.recv())
                if m.get("action") == "close":
                    raise HTTPException(502, "Sysnet Central refused the automation login")
                if want == "runcommands":
                    # with reply=true the server first acks {action:runcommands,result:OK}; the output
                    # then arrives as {action:msg,type:runcommands,result:...}
                    if m.get("action") == "msg" and m.get("type") == "runcommands":
                        return m
                    if m.get("action") == "runcommands" and m.get("result") != "OK":
                        return m  # error such as Access denied / Agent not connected
                    continue
                if m.get("action") == want:
                    return m
        return await asyncio.wait_for(_wait(), timeout)


def _platform(n: dict) -> str:
    d = (n.get("osdesc") or "").lower()
    if "windows" in d:
        return "windows"
    if any(k in d for k in ("mac", "darwin", "os x")):
        return "macos"
    if d:
        return "linux"
    aid = (n.get("agent") or {}).get("id")
    if aid in (1, 2, 3, 4, 34):
        return "windows"
    if aid in (16, 21, 29, 35):  # MeshAgent macOS x86-64 / ARM64 / universal
        return "macos"
    return "linux"


async def _devices() -> list[dict]:
    meshes = await _mesh({"action": "meshes"}, "meshes", 20)
    gnames = {m["_id"]: m.get("name", "") for m in meshes.get("meshes", [])}
    nodes = await _mesh({"action": "nodes"}, "nodes", 20)
    out = []
    for mid, lst in (nodes.get("nodes") or {}).items():
        for n in lst:
            out.append({"id": n["_id"], "name": n.get("name", ""), "group": gnames.get(mid, ""),
                        "online": bool((n.get("conn") or 0) & 1), "os": n.get("osdesc") or "",
                        "platform": _platform(n), "ip": n.get("ip") or ""})
    return sorted(out, key=lambda x: (x["group"].lower(), x["name"].lower()))


# ---------------------------------------------------------------- run engine
# Every library script is executed inside a fixed wrapper (Phase 1, audit 2026-12-11). The wrapper is NOT part
# of the approved body/hash: it only (1) writes the approved body to a temp file, (2) runs it in a child
# process with an agent-side timeout that kills the process tree, and (3) prints one line
#   __SYSNET_RESULT={"exit":<code|null>,"timeout":<bool>,"ms":<n>,"user":"<account>"}
# so the portal records the real exit code, duration and run-as account instead of guessing from text.
WRAPPER_VERSION = 1
_PAT_MISSING = re.compile(r"MISSING_COUNT=(\d+)")
_PAT_REBOOT = re.compile(r"REBOOT_REQUIRED=(True|False)", re.I)
_PAT_RESULT = re.compile(r"^__SYSNET_RESULT=(\{.*\})\s*$", re.M)
_PAT_ITEM_FAIL = re.compile(r"^\[(FAILED|ABORTED)\]|winget not found", re.M)


def _wrap(body: str, platform: str, timeout_s: int) -> str:
    b64 = base64.b64encode(body.encode("utf-8")).decode()
    if platform == "windows":
        return (
            "$ErrorActionPreference='Continue';"
            "$f=Join-Path $env:windir ('Temp\\sysnet-'+[guid]::NewGuid().ToString('N')+'.ps1');"
            f"[IO.File]::WriteAllText($f,[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64}')),(New-Object Text.UTF8Encoding $true));"
            "$psi=New-Object Diagnostics.ProcessStartInfo;$psi.FileName=\"$env:windir\\System32\\WindowsPowerShell\\v1.0\\powershell.exe\";"
            "$psi.Arguments='-NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"'+$f+'\"';"
            "$psi.UseShellExecute=$false;$psi.RedirectStandardOutput=$true;$psi.RedirectStandardError=$true;$psi.CreateNoWindow=$true;"
            "$sw=[Diagnostics.Stopwatch]::StartNew();$p=[Diagnostics.Process]::Start($psi);"
            "$o=$p.StandardOutput.ReadToEndAsync();$e=$p.StandardError.ReadToEndAsync();"
            f"$to=-not $p.WaitForExit({int(timeout_s) * 1000});"
            "if($to){& taskkill.exe /PID $p.Id /T /F 2>&1 | Out-Null;[void]$p.WaitForExit(10000)};"
            "$out=$o.Result;$err=$e.Result;Remove-Item $f -Force -ErrorAction SilentlyContinue;"
            "if($out){$out.TrimEnd()};if($err){'--- stderr ---';$err.TrimEnd()};"
            "$rc=$null;if(-not $to){$rc=$p.ExitCode};"
            "'__SYSNET_RESULT='+(@{exit=$rc;timeout=$to;ms=$sw.ElapsedMilliseconds;"
            "user=[Security.Principal.WindowsIdentity]::GetCurrent().Name}|ConvertTo-Json -Compress)"
        )
    t = int(timeout_s)
    return (
        "F=$(mktemp /tmp/sysnet-XXXXXX); "
        f"printf '%s' '{b64}' | base64 -d > \"$F\" 2>/dev/null || printf '%s' '{b64}' | base64 -D > \"$F\"; "
        "SH=$(command -v bash || echo /bin/sh); S=$(date +%s); "
        f"if command -v timeout >/dev/null 2>&1; then timeout -k 10 {t} \"$SH\" \"$F\" 2>&1; RC=$?; [ $RC -eq 124 ] && TO=true || TO=false; "
        f"else perl -e 'alarm shift; exec @ARGV' {t} \"$SH\" \"$F\" 2>&1; RC=$?; [ $RC -eq 142 ] && TO=true || TO=false; fi; "
        "rm -f \"$F\"; MS=$(( ($(date +%s) - S) * 1000 )); [ \"$TO\" = true ] && RC=null; "
        "echo \"__SYSNET_RESULT={\\\"exit\\\":$RC,\\\"timeout\\\":$TO,\\\"ms\\\":$MS,\\\"user\\\":\\\"$(id -un)\\\"}\""
    )


_REDACT = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[private key redacted]"),
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|client[_-]?secret)\b(\s*[:=]\s*)(\S+)"), r"\1\2[redacted]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"), "Bearer [redacted]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[aws key redacted]"),
    (re.compile(r"\b(ghp|github_pat|glpat|xox[bp])_?[A-Za-z0-9_-]{16,}"), "[token redacted]"),
]


def _redact(text: str) -> str:
    for pat, sub in _REDACT:
        text = pat.sub(sub, text)
    return text


def _interpret(out: str):
    """-> (status, cleaned_output, exit_code, run_as, duration_ms) from the wrapper output."""
    m = None
    for m in _PAT_RESULT.finditer(out):
        pass
    if m is None:
        return "unknown", out, None, None, None
    try:
        r = json.loads(m.group(1))
    except Exception:
        return "unknown", out, None, None, None
    clean = (out[:m.start()] + out[m.end():]).strip()
    rc, to = r.get("exit"), bool(r.get("timeout"))
    if to:
        st = "timeout"
    elif rc is None:
        st = "unknown"
    elif rc != 0 or _PAT_ITEM_FAIL.search(clean):
        st = "failed"
    else:
        st = "success"
    return st, clean, rc, (str(r.get("user") or "")[:100] or None), (int(r["ms"]) if isinstance(r.get("ms"), (int, float)) else None)


async def _run_one(sem: asyncio.Semaphore, res_id: int, node_id: str, body: str, platform: str, timeout_s: int):
    async with sem:
        async with AsyncSessionLocal() as db:
            r = await db.get(PatchResult, res_id)
            if r.status != "queued":   # cancelled while waiting
                return
            r.status, r.started_at = "running", datetime.now()
            await db.commit()
        status, out, rc, run_as, dur = "failed", "", None, None, None
        try:
            m = await _mesh({"action": "runcommands", "nodeids": [node_id], "type": 2 if platform == "windows" else 0,
                             "cmds": _wrap(body, platform, timeout_s), "runAsUser": 0, "reply": True,
                             "responseid": f"portal{res_id}"},
                            "runcommands", timeout_s + 90)
            out = str(m.get("result", ""))
            if out in ("Access denied",):
                status = "denied"
            elif out in ("Agent not connected", "Invalid nodeid"):
                status = "offline"
            else:
                status, out, rc, run_as, dur = _interpret(out)
        except asyncio.TimeoutError:
            status, out = "timeout", f"No reply within {timeout_s + 90}s (agent-side timeout is {timeout_s}s; the device may have rebooted or lost connection)."
        except HTTPException as e:
            out = e.detail
        except Exception as e:  # network etc.
            out = f"Error: {type(e).__name__}"
        out = _redact(out)
        mc = _PAT_MISSING.findall(out)
        rb = _PAT_REBOOT.findall(out)
        async with AsyncSessionLocal() as db:
            r = await db.get(PatchResult, res_id)
            r.status, r.output, r.finished_at = status, out[:OUTPUT_CAP], datetime.now()
            r.exit_code, r.run_as, r.duration_ms = rc, run_as, dur
            r.missing_count = int(mc[-1]) if mc else None
            r.reboot_required = (1 if rb[-1].lower() == "true" else 0) if rb else None
            await db.commit()
            sec_event("patch_result", run_id=r.run_id, device=r.node_name, status=status, exit_code=rc, run_as=run_as,
                      duration_ms=dur, missing_count=r.missing_count, reboot_required=r.reboot_required,
                      wrapper=WRAPPER_VERSION)


async def _run_all(jobs):
    sem = asyncio.Semaphore(CONCURRENCY)
    await asyncio.gather(*(_run_one(sem, *j) for j in jobs), return_exceptions=True)


_tasks: set = set()


# ---------------------------------------------------------------- API
class ScriptIn(BaseModel):
    name: str = Field(min_length=3, max_length=150)
    description: str = Field(default="", max_length=2000)
    platform: str = Field(pattern="^(windows|linux|macos)$")
    category: str = Field(pattern="^(scan|patch|apps|reboot|inventory|maintenance|custom)$")
    risk: str = Field(pattern="^(low|medium|high)$")
    body: str = Field(min_length=1, max_length=20000)
    timeout_s: int = Field(default=900, ge=30, le=7200)
    enabled: bool = True


class RunIn(BaseModel):
    script_id: int
    node_ids: list[str] = Field(min_length=1, max_length=MAX_DEVICES)
    confirm: Optional[str] = None
    note: Optional[str] = Field(default=None, max_length=300)


def _sdict(s: PatchScript, body=True, ver: Optional[PatchScriptVersion] = None):
    d = {k: getattr(s, k) for k in ("id", "key", "name", "description", "platform", "category", "risk", "timeout_s",
                                    "version", "sha256", "builtin", "enabled", "updated_by")}
    d["updated_at"] = s.updated_at.isoformat() if s.updated_at else None
    if body:
        d["body"] = s.body
    d["approval"] = None if ver is None else {
        "status": ver.status or "pending", "author": ver.changed_by, "approved_by": ver.approved_by,
        "approved_at": ver.approved_at.isoformat() if ver.approved_at else None, "comment": ver.review_comment,
        "hash_ok": ver.sha256 == s.sha256 == _sha(s.body)}
    return d


def _rdict(r: PatchResult):
    return {"id": r.id, "node_id": r.node_id, "node_name": r.node_name, "status": r.status,
            "missing_count": r.missing_count, "reboot_required": r.reboot_required, "output": r.output,
            "exit_code": r.exit_code, "run_as": r.run_as, "duration_ms": r.duration_ms,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None}


async def _expire_stale(db: AsyncSession):
    """Results left queued/running by an API restart are marked interrupted."""
    if _tasks:
        return
    rows = (await db.execute(select(PatchResult).where(PatchResult.status.in_(["queued", "running"])))).scalars().all()
    for r in rows:
        r.status, r.finished_at = "interrupted", datetime.now()
        r.output = (r.output or "") + "\nPortal API restarted before a reply arrived; check the device."
    if rows:
        await db.commit()


@router.get("/devices")
async def devices(db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    try:
        devs = await _devices()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "Could not reach Sysnet Central")
    # latest scan/patch result per device (compliance view)
    q = (select(PatchResult, PatchRun.script_name).join(PatchRun, PatchRun.id == PatchResult.run_id)
         .where(PatchResult.missing_count.is_not(None) | PatchResult.reboot_required.is_not(None))
         .order_by(PatchResult.id.desc()).limit(2000))
    last = {}
    for r, sname in (await db.execute(q)).all():
        last.setdefault(r.node_id, {"missing_count": r.missing_count, "reboot_required": r.reboot_required,
                                    "checked_at": r.finished_at.isoformat() if r.finished_at else None, "by_script": sname})
    for d in devs:
        d["compliance"] = last.get(d["id"])
    return devs


@router.get("/scripts")
async def scripts(db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    await _ensure(db)
    rows = (await db.execute(select(PatchScript).order_by(PatchScript.platform, PatchScript.category, PatchScript.name))).scalars().all()
    return [_sdict(s, ver=await _current_version(db, s)) for s in rows]


def _ipr(request: Request):
    return request.headers.get("x-real-ip") or (request.client.host if request.client else None)


async def _audit(db, user, request, action, detail):
    db.add(AuditLog(user_id=user.id, action=action, detail=detail[:2000], ip_address=_ipr(request)))


@router.post("/scripts")
async def add_script(body: ScriptIn, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    await _ensure(db)
    key = "custom-" + hashlib.sha1(f"{body.name}{datetime.now()}".encode()).hexdigest()[:10]
    s = PatchScript(key=key, name=body.name, description=body.description, platform=body.platform, category=body.category,
                    risk=body.risk, body=body.body, timeout_s=body.timeout_s, version=1, sha256=_sha(body.body),
                    builtin=0, enabled=int(body.enabled), updated_by=user.email)
    db.add(s)
    await db.flush()
    db.add(PatchScriptVersion(script_id=s.id, version=1, body=s.body, sha256=s.sha256, changed_by=user.email, status="pending"))
    await _audit(db, user, request, "patch.script.create", f"{s.id} {s.name} v1 {s.sha256}")
    await db.commit()
    sec_event("patch_script_created", user=user.email, src_ip=_ipr(request), script_id=s.id, script=s.name, version=1,
              sha256=s.sha256, risk=s.risk)
    return _sdict(s)


@router.put("/scripts/{sid}")
async def edit_script(sid: int, body: ScriptIn, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    s = await db.get(PatchScript, sid)
    if not s:
        raise HTTPException(404, "Script not found")
    if s.builtin:
        raise HTTPException(400, "Built-in scripts are read-only; create a copy instead")
    changed = True  # any change (body, risk, category, platform) needs a fresh approval
    for k in ("name", "description", "platform", "category", "risk", "body", "timeout_s"):
        setattr(s, k, getattr(body, k))
    s.enabled, s.updated_by = int(body.enabled), user.email
    if changed:
        s.version += 1
        s.sha256 = _sha(body.body)
        db.add(PatchScriptVersion(script_id=s.id, version=s.version, body=s.body, sha256=s.sha256, changed_by=user.email,
                                  status="pending"))
    await _audit(db, user, request, "patch.script.edit", f"{s.id} {s.name} v{s.version} {s.sha256}")
    await db.commit()
    sec_event("patch_script_modified", user=user.email, src_ip=_ipr(request), script_id=s.id, script=s.name,
              version=s.version, sha256=s.sha256, body_changed=changed, risk=s.risk)
    return _sdict(s)


async def _busy_nodes(db: AsyncSession, script_id: int, ids: list) -> list:
    q = (select(PatchResult.node_id).join(PatchRun, PatchRun.id == PatchResult.run_id)
         .where(PatchRun.script_id == script_id, PatchResult.node_id.in_(ids), PatchResult.status.in_(["queued", "running"])))
    return list(dict.fromkeys(r[0] for r in (await db.execute(q)).all()))


@router.post("/runs")
async def start_run(body: RunIn, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    await _ensure(db)
    s = await db.get(PatchScript, body.script_id)
    if not s or not s.enabled:
        raise HTTPException(404, "Script not found or disabled")
    ver = await _current_version(db, s)
    if ver is None or (ver.status or "pending") != "approved":
        sec_event("patch_run_blocked", user=user.email, src_ip=_ipr(request), script=s.name, version=s.version, reason="not_approved")
        raise HTTPException(403, f"'{s.name}' v{s.version} is not approved. An approver (not the author) must approve it first.")
    if not (ver.sha256 == s.sha256 == _sha(s.body)):
        sec_event("patch_hash_mismatch", user=user.email, src_ip=_ipr(request), script=s.name, version=s.version,
                  approved_sha256=ver.sha256, current_sha256=_sha(s.body))
        raise HTTPException(409, "Script body does not match the approved version hash. Run blocked; contact Security.")
    if s.category not in ("scan", "inventory") and not (body.note or "").strip():
        raise HTTPException(400, "A change request / ticket reference is required for this script")
    ids = list(dict.fromkeys(body.node_ids))
    if len(ids) > CONFIRM_ABOVE and (body.confirm or "").strip().upper() != "RUN":
        raise HTTPException(400, f"More than {CONFIRM_ABOVE} devices: type RUN to confirm")
    try:
        devs = {d["id"]: d for d in await _devices()}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "Could not reach Sysnet Central")
    unknown = [i for i in ids if i not in devs]
    if unknown:
        raise HTTPException(400, "Unknown device(s) for the automation account")
    wrong = [devs[i]["name"] for i in ids if devs[i]["platform"] != s.platform]
    if wrong:
        raise HTTPException(400, f"Script is for {s.platform}; not valid for: {', '.join(wrong[:5])}")
    busy = await _busy_nodes(db, s.id, ids)
    if busy:
        sec_event("patch_run_blocked", user=user.email, src_ip=_ipr(request), script=s.name, version=s.version, reason="duplicate")
        raise HTTPException(409, "Already queued or running on: " + ", ".join(devs[i]["name"] for i in busy[:5])
                            + ". Wait for it to finish or cancel that run.")
    run = PatchRun(script_id=s.id, script_name=s.name, script_version=s.version, script_sha256=s.sha256,
                   requested_by=user.email, ip_address=_ipr(request),
                   note=body.note, device_count=len(ids), approved_by=ver.approved_by, approved_at=ver.approved_at)
    db.add(run)
    await db.flush()
    jobs = []
    for i in ids:
        d = devs[i]
        r = PatchResult(run_id=run.id, node_id=i, node_name=d["name"], status="queued" if d["online"] else "offline",
                        output=None if d["online"] else "Device offline when the run started.",
                        finished_at=None if d["online"] else datetime.now())
        db.add(r)
        await db.flush()
        if d["online"]:
            jobs.append((r.id, i, s.body, s.platform, s.timeout_s))
    await _audit(db, user, request, "patch.run", f"run {run.id}: {s.name} v{s.version} {s.sha256[:12]} on {len(ids)} device(s)")
    await db.commit()
    sec_event("patch_run_started", user=user.email, src_ip=_ipr(request), run_id=run.id, script=s.name, version=s.version,
              sha256=s.sha256, risk=s.risk, category=s.category, approved_by=ver.approved_by, devices=len(ids),
              device_names=[devs[i]["name"] for i in ids][:50], change_ref=body.note)
    if jobs:
        t = asyncio.create_task(_run_all(jobs))
        _tasks.add(t)
        t.add_done_callback(_tasks.discard)
    return {"run_id": run.id, "queued": len(jobs), "offline": len(ids) - len(jobs)}


@router.get("/runs")
async def runs(db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    await _expire_stale(db)
    rows = (await db.execute(select(PatchRun).order_by(PatchRun.id.desc()).limit(200))).scalars().all()
    counts = {}
    if rows:
        q = (select(PatchResult.run_id, PatchResult.status, sqlfunc.count()).where(PatchResult.run_id.in_([r.id for r in rows]))
             .group_by(PatchResult.run_id, PatchResult.status))
        for rid, st, c in (await db.execute(q)).all():
            counts.setdefault(rid, {})[st] = c
    return [{"id": r.id, "script_name": r.script_name, "script_version": r.script_version, "requested_by": r.requested_by,
             "note": r.note, "device_count": r.device_count, "created_at": r.created_at.isoformat() if r.created_at else None,
             "counts": counts.get(r.id, {})} for r in rows]


@router.get("/runs/{rid}")
async def run_detail(rid: int, db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    await _expire_stale(db)
    r = await db.get(PatchRun, rid)
    if not r:
        raise HTTPException(404, "Run not found")
    res = (await db.execute(select(PatchResult).where(PatchResult.run_id == rid).order_by(PatchResult.node_name))).scalars()
    return {"id": r.id, "script_name": r.script_name, "script_version": r.script_version, "script_sha256": r.script_sha256,
            "requested_by": r.requested_by, "ip_address": r.ip_address, "note": r.note,
            "approved_by": r.approved_by, "approved_at": r.approved_at.isoformat() if r.approved_at else None,
            "cancelled_by": r.cancelled_by, "cancelled_at": r.cancelled_at.isoformat() if r.cancelled_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None, "results": [_rdict(x) for x in res]}


@router.get("/runs/{rid}/csv")
async def run_csv(rid: int, db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    d = await run_detail(rid, db, user)
    import csv, io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["run_id", "script", "version", "sha256", "approved_by", "requested_by", "device", "status", "exit_code", "run_as",
                "duration_s", "missing_count", "reboot_required", "started", "finished", "output_first_line"])
    for x in d["results"]:
        first = (x["output"] or "").strip().splitlines()[:1]
        w.writerow([d["id"], d["script_name"], d["script_version"], d["script_sha256"], d["approved_by"], d["requested_by"],
                    x["node_name"], x["status"], x["exit_code"], x["run_as"],
                    round(x["duration_ms"] / 1000, 1) if x["duration_ms"] is not None else None,
                    x["missing_count"], x["reboot_required"], x["started_at"], x["finished_at"], first[0][:200] if first else ""])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="patch-run-{rid}.csv"'})


@router.post("/runs/{rid}/cancel")
async def cancel_run(rid: int, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    """Cancel devices that have not been dispatched yet. A script already sent to a device cannot be stopped from here;
    the agent-side timeout still ends it."""
    r = await db.get(PatchRun, rid)
    if not r:
        raise HTTPException(404, "Run not found")
    rows = (await db.execute(select(PatchResult).where(PatchResult.run_id == rid, PatchResult.status == "queued"))).scalars().all()
    running = (await db.execute(select(sqlfunc.count()).select_from(PatchResult)
                                .where(PatchResult.run_id == rid, PatchResult.status == "running"))).scalar()
    for x in rows:
        x.status, x.finished_at = "cancelled", datetime.now()
        x.output = f"Cancelled by {user.email} before it was sent to the device."
    r.cancelled_by, r.cancelled_at = user.email, datetime.now()
    await _audit(db, user, request, "patch.run.cancel", f"run {rid}: {len(rows)} cancelled, {running} already running")
    await db.commit()
    sec_event("patch_run_cancelled", user=user.email, src_ip=_ipr(request), run_id=rid, cancelled=len(rows), still_running=running)
    return {"cancelled": len(rows), "still_running": running}


# ---------------------------------------------------------------- approvals (audit P1: PS-01/PS-02)
class ReviewIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    comment: str = Field(min_length=3, max_length=500)


@router.post("/scripts/{sid}/review")
async def review_script(sid: int, body: ReviewIn, request: Request, db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_patch_user)):
    await _ensure(db)
    s = await db.get(PatchScript, sid)
    if not s:
        raise HTTPException(404, "Script not found")
    if not await _is_approver(db, user):
        raise HTTPException(403, "You are not a Patch approver")
    ver = await _current_version(db, s)
    if ver is None:
        raise HTTPException(400, "No version to review")
    if ver.changed_by == user.email:
        sec_event("patch_self_approval_blocked", user=user.email, src_ip=_ipr(request), script=s.name, version=s.version)
        raise HTTPException(403, "You cannot approve your own script version (separation of duties)")
    if ver.sha256 != _sha(s.body):
        raise HTTPException(409, "Script body changed after this version was recorded; cannot approve")
    ver.status = "approved" if body.decision == "approve" else "rejected"
    ver.approved_by, ver.approved_at, ver.review_comment = user.email, datetime.now(), body.comment
    await _audit(db, user, request, f"patch.script.{ver.status}", f"{s.id} {s.name} v{s.version} {s.sha256}: {body.comment}")
    await db.commit()
    sec_event(f"patch_script_{ver.status}", user=user.email, src_ip=_ipr(request), script_id=s.id, script=s.name,
              version=s.version, sha256=s.sha256, author=ver.changed_by, risk=s.risk)
    return _sdict(s, ver=ver)


@router.get("/approvers")
async def list_approvers(db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    rows = (await db.execute(select(PatchApprover, User.email).join(User, User.id == PatchApprover.user_id))).all()
    admins = (await db.execute(select(User).where(User.is_admin == True, User.is_active == True))).scalars().all()  # noqa: E712
    ids = {a.user_id for a, _ in rows}
    return {"me_is_approver": user.id in ids,
            "approvers": [{"user_id": a.user_id, "email": e, "granted_by": a.granted_by,
                           "granted_at": a.granted_at.isoformat() if a.granted_at else None} for a, e in rows],
            "candidates": [{"user_id": u.id, "email": u.email} for u in admins if u.id not in ids]}


class ApproverIn(BaseModel):
    user_id: int


@router.post("/approvers")
async def grant_approver(body: ApproverIn, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    if body.user_id == user.id:
        raise HTTPException(403, "You cannot make yourself an approver")
    target = await db.get(User, body.user_id)
    if not target or not target.is_admin or not target.is_active:
        raise HTTPException(400, "Approvers must be active portal admins")
    # audit 2026-12-11 (D-H1): a freshly created admin cannot become an approver, so one admin cannot
    # create a second account and approve their own scripts the same day; and approvers must use MFA
    if target.created_at and (datetime.utcnow() - target.created_at) < timedelta(hours=APPROVER_MIN_ACCOUNT_AGE_H):
        sec_event("patch_approver_grant_blocked", user=user.email, src_ip=_ipr(request), target=target.email, reason="new_account")
        raise HTTPException(403, f"Account is younger than {APPROVER_MIN_ACCOUNT_AGE_H} hours; it cannot be an approver yet")
    mfa = await db.get(UserMFA, target.id)
    if not mfa or not mfa.enabled:
        raise HTTPException(400, "The approver must set up MFA first")
    if await db.get(PatchApprover, body.user_id):
        return {"ok": True}
    db.add(PatchApprover(user_id=body.user_id, granted_by=user.email))
    await _audit(db, user, request, "patch.approver.grant", f"approver granted to {target.email}")
    await db.commit()
    sec_event("patch_approver_granted", user=user.email, src_ip=_ipr(request), target=target.email)
    return {"ok": True}


@router.delete("/approvers/{uid}")
async def revoke_approver(uid: int, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    a = await db.get(PatchApprover, uid)
    if not a:
        raise HTTPException(404, "Not an approver")
    target = await db.get(User, uid)
    await db.delete(a)
    await _audit(db, user, request, "patch.approver.revoke", f"approver revoked from {target.email if target else uid}")
    await db.commit()
    sec_event("patch_approver_revoked", user=user.email, src_ip=_ipr(request), target=target.email if target else uid)
    return {"ok": True}


# ---------------------------------------------------------------- scheduled read-only scan
# Runs ONLY the approved, read-only scan scripts (win-scan / linux-scan / mac-scan) on every
# device the automation account can see, once per scheduled day. Nothing is installed.
# Env: PATCH_AUTOSCAN=on|off, PATCH_AUTOSCAN_TIME=HH:MM (container local time, default 08:00),
#      PATCH_AUTOSCAN_DAYS=daily | mon,tue,... (default daily)
AUTOSCAN_USER = "system:auto-scan"
AUTOSCAN_SCRIPTS = {"windows": "win-scan", "linux": "linux-scan", "macos": "mac-scan"}
_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
STALE_DAYS = 3


def _autoscan_cfg():
    on = os.environ.get("PATCH_AUTOSCAN", "on").strip().lower() not in ("off", "false", "0", "no")
    t = os.environ.get("PATCH_AUTOSCAN_TIME", "08:00").strip()
    try:
        hh, mm = (int(x) for x in t.split(":"))
        assert 0 <= hh < 24 and 0 <= mm < 60
    except Exception:
        hh, mm = 8, 0
    d = os.environ.get("PATCH_AUTOSCAN_DAYS", "daily").strip().lower()
    days = list(range(7)) if d in ("", "daily", "all") else [_DAYS.index(x.strip()[:3]) for x in d.split(",") if x.strip()[:3] in _DAYS]
    return {"enabled": on, "hh": hh, "mm": mm, "days": days or list(range(7))}


def _next_autoscan(now: datetime, cfg) -> Optional[datetime]:
    if not cfg["enabled"]:
        return None
    for i in range(8):
        d = (now + timedelta(days=i)).replace(hour=cfg["hh"], minute=cfg["mm"], second=0, microsecond=0)
        if d.weekday() in cfg["days"] and d > now:
            return d
    return None


def _scan_note(day: datetime) -> str:
    return f"Scheduled scan {day:%Y-%m-%d}"


async def _autoscan_ran(db: AsyncSession, day: datetime) -> bool:
    q = select(PatchRun.id).where(PatchRun.requested_by == AUTOSCAN_USER, PatchRun.note.like(_scan_note(day) + "%")).limit(1)
    return (await db.execute(q)).first() is not None


async def run_autoscan(trigger: str = "schedule", by: str = AUTOSCAN_USER) -> list[int]:
    """Start one run per platform with that platform's approved scan script. Returns run ids."""
    now = datetime.now()
    devs = await _devices()
    run_ids, jobs = [], []
    async with AsyncSessionLocal() as db:
        await _ensure(db)
        for plat, name in AUTOSCAN_SCRIPTS.items():
            targets = [d for d in devs if d["platform"] == plat]
            if not targets:
                continue
            s0 = (await db.execute(select(PatchScript).where(PatchScript.key == name))).scalar_one_or_none()
            if s0:
                busy = set(await _busy_nodes(db, s0.id, [d["id"] for d in targets]))
                targets = [d for d in targets if d["id"] not in busy]
                if not targets:
                    continue
            s = (await db.execute(select(PatchScript).where(PatchScript.key == name))).scalar_one_or_none()
            ver = await _current_version(db, s) if s else None
            if not s or not s.enabled or s.category != "scan" or ver is None or (ver.status or "") != "approved" \
                    or not (ver.sha256 == s.sha256 == _sha(s.body)):
                sec_event("patch_autoscan_skipped", script=name, reason="missing, disabled, not approved or hash mismatch")
                continue
            run = PatchRun(script_id=s.id, script_name=s.name, script_version=s.version, script_sha256=s.sha256,
                           requested_by=AUTOSCAN_USER, ip_address=None,
                           note=_scan_note(now) + ("" if trigger == "schedule" else f" (manual by {by})"),
                           device_count=len(targets), approved_by=ver.approved_by, approved_at=ver.approved_at)
            db.add(run)
            await db.flush()
            for d in targets:
                r = PatchResult(run_id=run.id, node_id=d["id"], node_name=d["name"],
                                status="queued" if d["online"] else "offline",
                                output=None if d["online"] else "Device offline when the scheduled scan started.",
                                finished_at=None if d["online"] else datetime.now())
                db.add(r)
                await db.flush()
                if d["online"]:
                    jobs.append((r.id, d["id"], s.body, s.platform, s.timeout_s))
            run_ids.append(run.id)
            sec_event("patch_run_started", user=by, run_id=run.id, script=s.name, version=s.version, sha256=s.sha256,
                      risk=s.risk, category=s.category, approved_by=ver.approved_by, devices=len(targets),
                      device_names=[d["name"] for d in targets][:50], change_ref=run.note, trigger=trigger)
        await db.commit()
    if jobs:
        t = asyncio.create_task(_run_all(jobs))
        _tasks.add(t)
        t.add_done_callback(_tasks.discard)
    return run_ids


_autoscan_state = {"last_error": None}


async def _retention():
    """Once a day: drop script output older than PATCH_OUTPUT_RETENTION_DAYS (metadata, status and exit code stay)."""
    if _autoscan_state.get("retention") == datetime.now().date():
        return
    _autoscan_state["retention"] = datetime.now().date()
    cut = datetime.now() - timedelta(days=OUTPUT_RETENTION_DAYS)
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(PatchResult).where(PatchResult.finished_at < cut, PatchResult.output.is_not(None),
                                                           ~PatchResult.output.like("[output removed%")))).scalars().all()
        for x in rows:
            x.output = f"[output removed after {OUTPUT_RETENTION_DAYS} days]"
        if rows:
            await db.commit()
            sec_event("patch_output_retention", removed=len(rows), days=OUTPUT_RETENTION_DAYS)


async def _autoscan_loop():
    await asyncio.sleep(30)
    while True:
        try:
            await _retention()
        except Exception:
            pass
        try:
            cfg = _autoscan_cfg()
            now = datetime.now()
            due = now.replace(hour=cfg["hh"], minute=cfg["mm"], second=0, microsecond=0)
            if cfg["enabled"] and now.weekday() in cfg["days"] and now >= due:
                async with AsyncSessionLocal() as db:
                    await _ensure(db)
                    done = await _autoscan_ran(db, now)
                if not done and _autoscan_state.get("tried") != now.date():
                    _autoscan_state["tried"] = now.date()   # at most one attempt per day if nothing could run
                    ids = await run_autoscan()
                    _autoscan_state["last_error"] = None if ids else "no scan script could run (approval/hash) or no devices"
        except Exception as e:  # Sysnet Central down etc.: retry in ~10 min, never crash the API
            _autoscan_state.pop("tried", None)
            _autoscan_state["last_error"] = f"{type(e).__name__}: {str(e)[:200]}"
            await asyncio.sleep(540)
        await asyncio.sleep(60)


def start_autoscan():
    t = asyncio.create_task(_autoscan_loop())
    _tasks_bg.add(t)
    return t


_tasks_bg: set = set()


@router.get("/status")
async def patch_status(db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    await _ensure(db)
    try:
        devs = await _devices()
        err = None
    except Exception:
        devs, err = [], "Could not reach Sysnet Central"
    q = (select(PatchResult).where(PatchResult.missing_count.is_not(None) | PatchResult.reboot_required.is_not(None))
         .order_by(PatchResult.id.desc()).limit(5000))
    lmc, lrb = {}, {}   # newest missing-count result and newest reboot result, per device
    for r in (await db.execute(q)).scalars().all():
        if r.missing_count is not None:
            lmc.setdefault(r.node_id, r)
        if r.reboot_required is not None:
            lrb.setdefault(r.node_id, r)
    now = datetime.now()
    out = {"total": len(devs), "online": sum(1 for d in devs if d["online"]), "up_to_date": 0, "needs_updates": 0,
           "missing_total": 0, "reboot_pending": 0, "not_scanned": 0, "stale": 0, "attention": [], "error": err}
    for d in devs:
        r, rb = lmc.get(d["id"]), lrb.get(d["id"])
        if r is None:   # never had an update scan (a reboot-only check does not count)
            out["not_scanned"] += 1
        elif r.finished_at and (now - r.finished_at).days >= STALE_DAYS:
            out["stale"] += 1
        mc = r.missing_count if r else 0
        if mc > 0:
            out["needs_updates"] += 1
            out["missing_total"] += mc
        elif r is not None:
            out["up_to_date"] += 1
        reboot = bool(rb and rb.reboot_required)
        if reboot:
            out["reboot_pending"] += 1
        if mc > 0 or reboot:
            out["attention"].append({"name": d["name"], "platform": d["platform"], "online": d["online"], "missing": mc,
                                     "reboot": reboot,
                                     "checked_at": r.finished_at.isoformat() if r and r.finished_at else None})
    out["attention"].sort(key=lambda x: (-x["missing"], x["name"].lower()))
    out["attention"] = out["attention"][:15]
    cfg = _autoscan_cfg()
    lr = (await db.execute(select(PatchRun).where(PatchRun.requested_by == AUTOSCAN_USER)
                           .order_by(PatchRun.id.desc()).limit(1))).scalar_one_or_none()
    nxt = _next_autoscan(now, cfg)
    out["autoscan"] = {"enabled": cfg["enabled"], "time": f"{cfg['hh']:02d}:{cfg['mm']:02d}",
                       "days": "daily" if len(cfg["days"]) == 7 else ",".join(_DAYS[i] for i in cfg["days"]),
                       "next_run": nxt.isoformat() if nxt else None,
                       "last_run": {"id": lr.id, "note": lr.note, "devices": lr.device_count,
                                    "at": lr.created_at.isoformat() + "Z" if lr.created_at else None} if lr else None,
                       "last_error": _autoscan_state["last_error"]}
    return out


@router.post("/autoscan/run")
async def autoscan_now(request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_patch_user)):
    """Admin 'Scan all now': same read-only scan scripts as the schedule."""
    try:
        ids = await run_autoscan(trigger="manual", by=user.email)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "Could not reach Sysnet Central")
    await _audit(db, user, request, "patch.autoscan", f"manual scan of all devices: runs {ids}")
    await db.commit()
    return {"run_ids": ids}
