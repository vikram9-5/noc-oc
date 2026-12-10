from fastapi import APIRouter, Depends, Query
from datetime import datetime
import time
from models import User
from auth import get_current_user
from services.zabbix import zabbix, build_rca_groups
from services.vm import vm
from schemas import Incident, RCAGroup, RCAProblem, MetricPoint

router = APIRouter(prefix="/api/incidents", tags=["incidents"])

SEVERITY_MAP = {
    "0": ("Not classified", 0), "1": ("Information", 1),
    "2": ("Warning", 2), "3": ("Average", 3),
    "4": ("High", 4), "5": ("Disaster", 5),
}


def _fmt_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    m = seconds // 60
    if m < 60:
        return f"{m}m"
    h, m = divmod(m, 60)
    return f"{h}h {m}m" if m else f"{h}h"


def _fmt_ts(ts: str) -> str:
    # Local (server) time, NOT UTC -- the frontend parses this naive string
    # as-is with no timezone conversion (parseISO on a string with no
    # offset), matching how GLPI's own date_creation/date fields are
    # already handled end-to-end (confirmed live: a GLPI ticket created at
    # this instant reads "2026-08-29 16:23:15" IST, the server's real local
    # time). Formatting Zabbix's clock as UTC here previously made every
    # incident/notification/report timestamp on the portal display ~5.5h
    # (IST offset) earlier than when the event actually happened.
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ts


@router.get("", response_model=list[Incident])
async def get_incidents(
    days: int = Query(30, ge=1, le=365),
    severity: str = Query(None),
    status_filter: str = Query(None, alias="status"),
    current_user: User = Depends(get_current_user),
):
    import time
    hostgroup = current_user.tenant.zabbix_hostgroup if current_user.tenant else ""
    now = int(time.time())
    time_from = now - (days * 86400)

    try:
        # get_events_window (not get_events): both time_from and now drift
        # every second here, so a plain exact-match cache would never hit --
        # this instead serves the last known result instantly and refreshes
        # it in the background (see its docstring).
        events = await zabbix.get_events_window(hostgroup, f"incidents-days:{days}", time_from, now)
    except Exception:
        return []

    # A flapping trigger (see get_events()'s docstring -- one host here fires
    # the same handful of problems continuously, thousands of times a day)
    # otherwise fills this list with thousands of near-duplicate rows: one
    # per flap, not one per actual problem. Collapse consecutive
    # occurrences of the same (host, problem) into a single row carrying an
    # occurrence count and the latest/most-recent timing -- this is also
    # what makes different day-range filters show visibly different,
    # meaningful data instead of the same page of raw flaps regardless of
    # window, since get_events()'s event cap is what a single day of a
    # flapping host alone can exhaust.
    grouped: dict[tuple, dict] = {}
    for e in events:
        hosts = e.get("hosts", [])
        host_name = hosts[0].get("name", "Unknown") if hosts else "Unknown"
        sev_label, sev_level = SEVERITY_MAP.get(e.get("severity", "0"), ("Unknown", 0))

        if severity and sev_label.lower() != severity.lower():
            continue

        r_clock = e.get("r_clock")
        is_resolved = bool(r_clock and r_clock != "0")
        status = "resolved" if is_resolved else "open"

        if status_filter and status_filter != status:
            continue
        if status_filter == "open" and is_resolved:
            continue

        problem_name = e.get("name", "Unknown")
        key = (host_name, problem_name)
        clock = int(e["clock"])
        g = grouped.get(key)
        if g is None or clock > g["_last_clock"]:
            duration = None
            if is_resolved:
                duration = _fmt_duration(int(r_clock) - clock)
            grouped[key] = {
                "_last_clock": clock,
                "_first_clock": g["_first_clock"] if g else clock,
                "_count": (g["_count"] + 1) if g else 1,
                "id": e["eventid"],
                "host": host_name,
                "problem": problem_name,
                "severity": sev_label,
                "severity_level": sev_level,
                "started_at": _fmt_ts(e["clock"]),
                "resolved_at": _fmt_ts(r_clock) if is_resolved else None,
                "duration": duration,
                "status": status,
            }
        else:
            g["_count"] += 1
            g["_first_clock"] = min(g["_first_clock"], clock)

    results = [
        Incident(
            id=g["id"], host=g["host"], problem=g["problem"],
            severity=g["severity"], severity_level=g["severity_level"],
            started_at=g["started_at"], resolved_at=g["resolved_at"],
            duration=g["duration"], status=g["status"],
            occurrences=g["_count"],
        )
        for g in grouped.values()
    ]
    results.sort(key=lambda i: i.started_at, reverse=True)
    return results


@router.get("/active", response_model=list[Incident])
async def get_active_incidents(current_user: User = Depends(get_current_user)):
    hostgroup = current_user.tenant.zabbix_hostgroup if current_user.tenant else ""
    try:
        problems = await zabbix.get_active_problems(hostgroup)
    except Exception:
        return []

    results = []
    for p in problems:
        sev_label, sev_level = SEVERITY_MAP.get(p.get("severity", "0"), ("Unknown", 0))
        results.append(Incident(
            id=p["eventid"],
            host=p.get("hosts", [{}])[0].get("name", "Unknown") if p.get("hosts") else "Unknown",
            problem=p.get("name", "Unknown"),
            severity=sev_label,
            severity_level=sev_level,
            started_at=_fmt_ts(p["clock"]),
            status="open",
        ))
    return results


@router.get("/rca", response_model=list[RCAGroup])
async def get_rca_groups(current_user: User = Depends(get_current_user)):
    """
    Root-cause groupings among currently active problems: a Firewall/Switch
    availability problem paired with the Server/Storage/NVR/AP/Website
    availability problems that started within 30 minutes of it. Same rule as
    /root/zabbix_rca_correlate.py, which separately writes these as [RCA]
    messages directly onto the symptom events in Zabbix -- this endpoint is
    the same correlation, computed live for the portal (not dependent on
    that cron job having run yet).
    """
    hostgroup = current_user.tenant.zabbix_hostgroup if current_user.tenant else ""
    try:
        problems = await zabbix.get_active_problems(hostgroup)
    except Exception:
        return []

    def to_rca_problem(p: dict) -> RCAProblem:
        return RCAProblem(id=p["eventid"], host=p["host"], problem=p.get("name", "Unknown"),
                           started_at=_fmt_ts(p["clock"]))

    groups = build_rca_groups(problems)

    async def evidence_for(cause: dict) -> list[MetricPoint]:
        # ICMP packet-loss % on the cause host, from 5 min before it started
        # to now (or the correlation window, whichever is shorter) -- the
        # actual metric behind the RCA claim, not just a text assertion.
        host_key = cause.get("host_key", "")
        if not host_key:
            return []
        start = int(cause["clock"]) - 300
        now = int(time.time())
        end = min(now, int(cause["clock"]) + 1800)
        query = 'zabbix_icmppingloss{host="%s"}' % host_key.replace('"', '\\"')
        try:
            result = await vm.query_range(query, start, end, step="60s")
        except Exception:
            return []
        if not result:
            return []
        return [MetricPoint(timestamp=int(ts), value=float(val))
                for ts, val in result[0].get("values", [])]

    return [
        RCAGroup(
            cause=to_rca_problem(g["cause"]),
            symptoms=[to_rca_problem(s) for s in g["symptoms"]],
            evidence=await evidence_for(g["cause"]),
        )
        for g in groups
    ]
