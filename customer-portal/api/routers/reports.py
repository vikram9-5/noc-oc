from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import datetime
from models import User, Tenant
from auth import get_current_user
from database import get_db
from services.zabbix import is_host_down_event, zabbix, compute_host_downtime, clamp_to_monitoring
from services.glpi import glpi
from services.pdf_gen import generate_report_pdf
from services.llm import report_summary
from config import settings
import csv
import io
import time
import hmac
import hashlib

router = APIRouter(prefix="/api/reports", tags=["reports"])


def _build_report_csv(tenant_name: str, period: str, summary: dict,
                       sla_entries: list[dict], incidents: list[dict], tickets: list[dict],
                       data_warning: str | None = None) -> bytes:
    """Plain-CSV counterpart to generate_report_pdf(): same underlying data,
    laid out as stacked labeled tables (CSV has no concept of multiple
    sheets/sections) so it drops straight into Excel/Sheets or a script for
    further analysis -- unlike the PDF, nothing is trimmed for readability
    (e.g. 100%-uptime/zero-incident hosts are kept, not folded into a count).
    """
    buf = io.StringIO()
    w = csv.writer(buf)

    w.writerow(["Report Period", period])
    w.writerow(["Tenant", tenant_name])
    w.writerow(["Generated At", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    if data_warning:
        w.writerow(["WARNING", data_warning])
    w.writerow([])

    w.writerow(["SUMMARY"])
    w.writerow(["Metric", "Value"])
    for key, label in [
        ("overall_uptime", "Overall Uptime %"), ("total_incidents", "Total Incidents"),
        ("total_downtime_minutes", "Total Downtime (minutes)"), ("tickets_total", "Total Tickets"),
        ("tickets_resolved", "Tickets Resolved"), ("avg_resolve", "Avg Resolve Time"),
        ("avg_ack", "Avg Acknowledge Time"), ("worst_host", "Worst Performing Host"),
        ("worst_host_uptime", "Worst Host Uptime %"),
    ]:
        w.writerow([label, summary.get(key)])
    w.writerow([])

    w.writerow(["SLA BY HOST"])
    w.writerow(["Host", "Uptime %", "Downtime (minutes)", "Incidents", "Status"])
    for e in sla_entries:
        w.writerow([e["host"], e["uptime_pct"], e["downtime_minutes"], e["incidents"], e["status"]])
    w.writerow([])

    w.writerow(["INCIDENTS"])
    w.writerow(["Host", "Problem", "Severity", "Started At", "Duration"])
    for i in incidents:
        w.writerow([i["host"], i["problem"], i["severity"], i["started_at"], i["duration"]])
    w.writerow([])

    w.writerow(["TICKETS"])
    w.writerow(["ID", "Title", "Status", "Priority", "Created At", "Resolved In"])
    for t in tickets:
        w.writerow([t["id"], t["title"], t["status"], t["priority"], t["created_at"], t["resolved_in"]])

    return buf.getvalue().encode("utf-8-sig")  # BOM so Excel opens UTF-8 (e.g. ✅/⚠ in host names) without mangling it


def _fmt_duration(seconds) -> str:
    """Render a second count the way a human reads it: "45s", "12m", "2h 5m"."""
    if not seconds:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, _ = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


async def build_tenant_report(
    tenant: Tenant | None,
    period_type: str,
    format: str,
    day: int | None = None,
    month: int | None = None,
    year: int | None = None,
) -> tuple[bytes, str, str, dict]:
    """Core report builder, shared by the logged-in-customer endpoint below
    and anything else that needs a tenant's report (e.g. the team-channel
    push script) -- pulled out of generate_report() so that code lives in
    exactly one place instead of being copy-pasted per caller.

    Returns (content_bytes, filename, media_type, summary).
    """
    hostgroup = tenant.zabbix_hostgroup if tenant else ""
    entity_id = tenant.glpi_entity_id if tenant else 0

    # Local (server/IST) time throughout, not UTC -- see incidents.py's
    # _fmt_ts comment. Forcing UTC here had two compounding effects: (1) for
    # ~5.5h after midnight IST each day, now.month/now.year would still read
    # the PREVIOUS UTC date, so a report requested for "this month" right
    # after midnight IST picked the wrong month; (2) period_start/period_end
    # marked a UTC calendar month, not an IST one, so the month's first/last
    # ~5.5h of events and tickets were silently outside the queried window.
    now = datetime.now()
    target_year = year or now.year
    target_month = month or now.month
    target_day = day or now.day

    if period_type == "daily":
        period_start = int(datetime(target_year, target_month, target_day, 0, 0, 0).timestamp())
        period_end = min(
            int(datetime(target_year, target_month, target_day, 23, 59, 59).timestamp()),
            int(now.timestamp())
        )
        period_label = datetime(target_year, target_month, target_day).strftime("%d %B %Y")
        filename_part = f"{target_year}_{target_month:02d}_{target_day:02d}"
    elif period_type == "yearly":
        period_start = int(datetime(target_year, 1, 1).timestamp())
        period_end = min(
            int(datetime(target_year, 12, 31, 23, 59, 59).timestamp()),
            int(now.timestamp())
        )
        period_label = str(target_year)
        filename_part = f"{target_year}"
    else:  # "monthly"
        from calendar import monthrange
        _, days_in_month = monthrange(target_year, target_month)
        period_start = int(datetime(target_year, target_month, 1).timestamp())
        period_end = min(
            int(datetime(target_year, target_month, days_in_month, 23, 59, 59).timestamp()),
            int(now.timestamp())
        )
        period_label = datetime(target_year, target_month, 1).strftime("%B %Y")
        filename_part = f"{target_year}_{target_month:02d}"

    # Uptime only over the monitored part of the period (tickets below still
    # use the full period). Nothing monitored at all -> refuse, rather than
    # hand out a report showing every host at 100%.
    sla_start, monitoring_note, no_data = await clamp_to_monitoring(period_start, period_end)
    if no_data:
        raise HTTPException(status_code=404, detail=f"{period_label}: {monitoring_note}")
    period_minutes = (period_end - sla_start) / 60

    # SLA data. Per-host event caps (not one shared global cap) -- see
    # get_events_per_host()'s docstring: this environment has a handful of
    # hosts whose triggers flap thousands of times a period, and a global cap
    # let those few hosts crowd every other host's events out of the result
    # entirely, understating (or zeroing out) everyone else's downtime.
    EVENTS_PER_HOST_MAX = 3000
    try:
        hosts = await zabbix.get_hosts(hostgroup)
        events, truncated_hosts = await zabbix.get_events_per_host(
            hostgroup, sla_start, period_end, per_host_max=EVENTS_PER_HOST_MAX
        )
    except Exception:
        hosts, events, truncated_hosts = [], [], []

    # SLA/uptime must only reflect events that actually affect availability
    # -- Zabbix's own event feed mixes in performance/capacity/notice-level
    # triggers (memory usage high, disk space low, a background service not
    # running) alongside real reachability failures, and counting ALL of
    # them as "downtime" is how a host with a flapping "Memory utilization
    # is high (Disaster)" trigger firing every ~30min (never actually
    # unreachable) showed up as 0.08% uptime for the whole period once the
    # per-host cap fix above stopped hiding it. `scope=availability` is the
    # same tag zabbix_tagger.py already applies and setup_alerting.py /
    # zabbix_rca_correlate.py already key off of for "this is an actual
    # availability problem" -- reusing it here instead of inventing a
    # second definition of "down". An event with no scope tag at all isn't
    # counted (same call RCA correlation already makes for a missing tag).
    availability_events = [
        e for e in events
        if is_host_down_event(e)
    ]

    host_downtime, host_incidents = compute_host_downtime(availability_events, period_end)

    sla_entries = []
    for h in hosts:
        h_name = h.get("name", h.get("host", "Unknown"))
        dt_min = host_downtime.get(h_name, 0)
        uptime_pct = max(0, 100 - (dt_min / max(period_minutes, 1) * 100))
        sla_entries.append({
            "host": h_name,
            "uptime_pct": round(uptime_pct, 3),
            "downtime_minutes": dt_min,
            "incidents": host_incidents.get(h_name, 0),
            "status": "excellent" if uptime_pct >= 99.9 else ("good" if uptime_pct >= 99 else ("warning" if uptime_pct >= 95 else "critical")),
        })
    # Worst offenders first -- the point of this table is to show which host
    # needs attention, not to match host.get()'s arbitrary ordering.
    sla_entries.sort(key=lambda e: e["uptime_pct"])
    overall_uptime = sum(e["uptime_pct"] for e in sla_entries) / max(len(sla_entries), 1)
    worst_host = sla_entries[0] if sla_entries and sla_entries[0]["uptime_pct"] < 99.9 else None

    # A host at 100% uptime with zero incidents has nothing to report -- on a
    # site with dozens of hosts, printing 60+ identical "100% / 0 / 0 /
    # EXCELLENT" rows buries the 2-3 that actually need attention (which is
    # the exact complaint: a wall of rows with nothing to look at). Keep only
    # the hosts with something to show and fold the rest into one line.
    sla_report_rows = [e for e in sla_entries if e["incidents"] > 0 or e["uptime_pct"] < 100]
    sla_perfect_count = len(sla_entries) - len(sla_report_rows)

    # Incidents -- availability_events isn't globally clock-sorted (it's
    # concatenated per-host from get_events_per_host, unlike the old single
    # global query), so sort before taking the most recent slice.
    recent_availability_events = sorted(availability_events, key=lambda e: int(e["clock"]), reverse=True)
    incidents_data = []
    for e in recent_availability_events[:30]:
        event_hosts = e.get("hosts", [])
        h_name = event_hosts[0].get("name", "Unknown") if event_hosts else "Unknown"
        r_clock = e.get("r_clock")
        if r_clock and r_clock != "0":
            secs = int(r_clock) - int(e["clock"])
            m = secs // 60
            dur = f"{m // 60}h {m % 60}m" if m >= 60 else f"{m}m"
        else:
            dur = "Ongoing"
        incidents_data.append({
            "host": h_name,
            "problem": e.get("name", "Unknown"),
            "severity": {0: "Not classified", 1: "Info", 2: "Warning", 3: "Average", 4: "High", 5: "Disaster"}.get(int(e.get("severity", 0)), "Unknown"),
            # Local (server) time, not UTC -- see incidents.py's _fmt_ts comment;
            # same bug, same fix, kept consistent with how the PDF's other
            # timestamps and GLPI's own dates are already displayed.
            "started_at": datetime.fromtimestamp(int(e["clock"])).strftime("%Y-%m-%d %H:%M"),
            "duration": dur,
        })

    # Tickets -- page backward from now until date_creation crosses
    # period_start (see get_tickets_since()'s docstring: a flat limit=500
    # here used to cover barely 5 days on this environment's ticket volume,
    # so anything from earlier in a "monthly"/"yearly" report's period was
    # silently missing), then filter to the requested period client-side
    # (GLPI's plain Ticket listing has no built-in date-range param).
    TICKETS_MAX = 20000
    try:
        candidate_tickets, tickets_truncated = await glpi.get_tickets_since(
            entity_id, since_ts=period_start, max_tickets=TICKETS_MAX
        )
    except Exception:
        candidate_tickets, tickets_truncated = [], False

    def _in_period(t: dict) -> bool:
        dc = t.get("date_creation")
        if not dc:
            return False
        try:
            # GLPI's date_creation is already local (IST) wall-clock, same as
            # period_start/period_end above -- no tzinfo forcing needed, a
            # naive .timestamp() converts using system local time (IST).
            dt = datetime.fromisoformat(str(dc).replace(" ", "T"))
        except ValueError:
            return False
        return period_start <= int(dt.timestamp()) <= period_end

    raw_tickets = [t for t in candidate_tickets if _in_period(t)]
    raw_tickets.sort(key=lambda t: t.get("date_creation", ""), reverse=True)

    STATUS_MAP = {1: "New", 2: "In Progress", 3: "Planned", 4: "Pending", 5: "Solved", 6: "Closed"}
    PRIORITY_MAP = {1: "Very Low", 2: "Low", 3: "Medium", 4: "High", 5: "Very High", 6: "Major"}
    tickets_data = [{
        "id": t.get("id"),
        "title": t.get("name", "Untitled"),
        "status": STATUS_MAP.get(t.get("status", 1), "Unknown"),
        "priority": PRIORITY_MAP.get(t.get("priority", 3), "Medium"),
        "created_at": str(t.get("date_creation", ""))[:16],
        "resolved_in": _fmt_duration(t.get("solve_delay_stat")) if t.get("status") in (5, 6) else "Open",
    } for t in raw_tickets]

    # Ticket performance: how fast the team is actually acknowledging and
    # resolving, not just how many tickets there were.
    resolved_tickets = [t for t in raw_tickets if t.get("status") in (5, 6)]
    resolve_times = [t["solve_delay_stat"] for t in resolved_tickets if t.get("solve_delay_stat")]
    ack_times = [t["takeintoaccount_delay_stat"] for t in raw_tickets if t.get("takeintoaccount_delay_stat")]

    warnings = [monitoring_note] if monitoring_note else []
    if truncated_hosts:
        shown = ", ".join(truncated_hosts[:5])
        more = f" and {len(truncated_hosts) - 5} more" if len(truncated_hosts) > 5 else ""
        warnings.append(
            f"Very high alert volume on: {shown}{more} -- their downtime/incident "
            f"figures above may be understated (hit the {EVENTS_PER_HOST_MAX:,}-event "
            f"per-host limit). All other hosts' figures are complete."
        )
    if tickets_truncated:
        warnings.append(
            f"Very high ticket volume this period -- some tickets from earlier in "
            f"the period may be missing (hit the {TICKETS_MAX:,}-ticket lookback limit)."
        )
    data_warning = " ".join(warnings) if warnings else None

    summary = {
        "overall_uptime": round(overall_uptime, 2),
        "total_incidents": len(availability_events),
        "total_downtime_minutes": sum(host_downtime.values()),
        "tickets_total": len(raw_tickets),
        "tickets_resolved": len(resolved_tickets),
        "avg_resolve": _fmt_duration(sum(resolve_times) / len(resolve_times)) if resolve_times else "—",
        "avg_ack": _fmt_duration(sum(ack_times) / len(ack_times)) if ack_times else "—",
        "worst_host": worst_host["host"] if worst_host else None,
        "worst_host_uptime": worst_host["uptime_pct"] if worst_host else None,
    }

    tenant_name = tenant.name if tenant else "Customer"
    tenant_slug = tenant.slug if tenant else "customer"

    if format == "csv":
        csv_bytes = _build_report_csv(
            tenant_name=tenant_name,
            period=period_label,
            summary=summary,
            sla_entries=sla_entries,  # unfiltered -- CSV is for data analysis, not the PDF's human-readability trim
            incidents=incidents_data,
            tickets=tickets_data,
            data_warning=data_warning,
        )
        filename = f"report_{tenant_slug}_{period_type}_{filename_part}.csv"
        return csv_bytes, filename, "text/csv", summary

    # Plain-language paragraph for the Executive Summary (and the Teams card,
    # which reads it back out of `summary`). None if the LLM is off/busy --
    # the report then goes out exactly as before.
    summary["ai_summary"] = await report_summary(
        (tenant.id if tenant else 0, period_type, filename_part),
        period_label, summary, sla_entries, incidents_data,
    )

    pdf_bytes = generate_report_pdf(
        tenant_name=tenant_name,
        period=period_label,
        summary=summary,
        sla_entries=sla_report_rows,
        sla_perfect_count=sla_perfect_count,
        overall_uptime=round(overall_uptime, 3),
        incidents=incidents_data,
        tickets=tickets_data,
        company_name=settings.PORTAL_COMPANY_NAME,
        data_warning=data_warning,
    )

    filename = f"report_{tenant_slug}_{period_type}_{filename_part}.pdf"
    return pdf_bytes, filename, "application/pdf", summary


@router.get("/generate")
async def generate_report(
    period_type: str = Query("monthly", pattern="^(daily|monthly|yearly)$"),
    format: str = Query("pdf", pattern="^(pdf|csv)$"),
    day: int = Query(None, ge=1, le=31),
    month: int = Query(None, ge=1, le=12),
    year: int = Query(None, ge=2020, le=2100),
    current_user: User = Depends(get_current_user),
):
    """Generate and return a PDF or CSV report for the given day/month/year, per period_type."""
    content, filename, media_type, _summary = await build_tenant_report(
        current_user.tenant, period_type, format, day, month, year
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ── Signed download link (no login) ─────────────────────────────────────────
# Used by scripts/send_team_report.py to put a "View Full Report" button in
# the Teams/Slack card: the card can't attach the PDF binary itself, so it
# links here instead. Signed + time-limited rather than session/JWT-gated
# because the link is opened by whoever's reading the team channel, not
# necessarily someone with a portal login.
def sign_report_link(tenant_id: int, period_type: str, format: str,
                      day: int | None, month: int | None, year: int | None, exp: int) -> str:
    msg = f"{tenant_id}:{period_type}:{format}:{day}:{month}:{year}:{exp}"
    return hmac.new(settings.SECRET_KEY.encode(), msg.encode(), hashlib.sha256).hexdigest()


@router.get("/download")
async def download_report_signed(
    tenant_id: int,
    exp: int,
    sig: str,
    period_type: str = Query("daily", pattern="^(daily|monthly|yearly)$"),
    format: str = Query("pdf", pattern="^(pdf|csv)$"),
    day: int = Query(None, ge=1, le=31),
    month: int = Query(None, ge=1, le=12),
    year: int = Query(None, ge=2020, le=2100),
    db: AsyncSession = Depends(get_db),
):
    if time.time() > exp:
        raise HTTPException(status_code=410, detail="This report link has expired")
    expected_sig = sign_report_link(tenant_id, period_type, format, day, month, year, exp)
    if not hmac.compare_digest(expected_sig, sig):
        raise HTTPException(status_code=403, detail="Invalid or tampered report link")

    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    content, filename, media_type, _summary = await build_tenant_report(
        tenant, period_type, format, day, month, year
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )
