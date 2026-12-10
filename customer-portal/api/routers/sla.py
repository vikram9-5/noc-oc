import csv
import html
import io
import re
from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.responses import Response
from datetime import datetime
from config import settings
from services.pdf_gen import generate_sla_pdf, generate_ticket_sla_pdf
from services.glpi import glpi
from models import User
from auth import get_current_user
from services.zabbix import is_host_down_event, zabbix, compute_host_downtime, clamp_to_monitoring
from schemas import SLAReport, SLAEntry, TicketSLAReport, TicketSLARow, TicketSLAItem
import time
from typing import Annotated

router = APIRouter(prefix="/api/sla", tags=["sla"])


def _sla_status(uptime_pct: float) -> str:
    if uptime_pct >= 99.9:
        return "excellent"
    elif uptime_pct >= 99.0:
        return "good"
    elif uptime_pct >= 95.0:
        return "warning"
    return "critical"


def _period_bounds(period_type: str, day: int | None, month: int | None, year: int | None
                   ) -> tuple[int, int, str, str, datetime]:
    """(period_start, period_end, label, filename_part, now) for a daily /
    monthly / yearly SLA period -- same bounds as routers/reports.py's
    build_tenant_report, so the SLA page and the full report agree."""
    # Local (server/IST) time, not UTC -- see routers/incidents.py's _fmt_ts
    # comment. UTC here meant "this month" briefly read the wrong month for
    # ~5.5h after midnight IST, and period_start marked a UTC calendar month
    # (~5.5h into the IST 1st), silently excluding any downtime in that gap.
    now = datetime.now()
    target_year = year or now.year
    target_month = month or now.month
    target_day = day or now.day

    try:
        if period_type == "daily":
            start = datetime(target_year, target_month, target_day)
            end = datetime(target_year, target_month, target_day, 23, 59, 59)
            label = start.strftime("%d %B %Y")
            filename_part = f"{target_year}_{target_month:02d}_{target_day:02d}"
        elif period_type == "yearly":
            start = datetime(target_year, 1, 1)
            end = datetime(target_year, 12, 31, 23, 59, 59)
            label = str(target_year)
            filename_part = f"{target_year}"
        else:  # "monthly"
            from calendar import monthrange
            _, days_in_month = monthrange(target_year, target_month)
            start = datetime(target_year, target_month, 1)
            end = datetime(target_year, target_month, days_in_month, 23, 59, 59)
            label = start.strftime("%B %Y")
            filename_part = f"{target_year}_{target_month:02d}"
    except ValueError:  # e.g. 31 Feb
        raise HTTPException(status_code=400, detail="Invalid date")

    # Cap at now
    return int(start.timestamp()), min(int(end.timestamp()), int(now.timestamp())), label, filename_part, now


@router.get("", response_model=SLAReport)
async def get_sla(
    month: int = Query(None, ge=1, le=12),
    year: int = Query(None, ge=2020, le=2100),
    current_user: User = Depends(get_current_user),
    # Plain defaults (via Annotated) so direct callers like assistant.py's
    # sla_summary, which only pass month/year, still get a monthly report.
    period_type: Annotated[str, Query(pattern="^(daily|monthly|yearly)$")] = "monthly",
    day: Annotated[int | None, Query(ge=1, le=31)] = None,
):
    hostgroup = current_user.tenant.zabbix_hostgroup if current_user.tenant else ""
    period_start, period_end, period_label, _, now = _period_bounds(period_type, day, month, year)
    if period_start > now.timestamp():
        return SLAReport(period=period_label, overall_uptime=0, entries=[],
                         data_warning="This period hasn't started yet.", no_data=True)

    period_start, monitoring_note, no_data = await clamp_to_monitoring(period_start, period_end)
    if no_data:
        return SLAReport(period=period_label, overall_uptime=0, entries=[],
                         data_warning=monitoring_note, no_data=True)
    period_minutes = (period_end - period_start) / 60

    # Get hosts
    try:
        hosts = await zabbix.get_hosts(hostgroup)
    except Exception:
        hosts = []

    # Get all problem events in period -- per-host event caps (not one shared
    # global cap), same reasoning as routers/reports.py's build_tenant_report
    # (see get_events_per_host()'s docstring): a global cap let the 2-3
    # noisiest hosts crowd every other host's events out of the result
    # entirely, understating (or zeroing out) everyone else's downtime.
    EVENTS_PER_HOST_MAX = 3000
    try:
        events, truncated_hosts = await zabbix.get_events_per_host(
            hostgroup, period_start, period_end, per_host_max=EVENTS_PER_HOST_MAX
        )
    except Exception:
        events, truncated_hosts = [], []

    # SLA/uptime must only reflect events that actually affect availability,
    # same as routers/reports.py -- Zabbix's event feed also carries
    # performance/capacity/notice-level triggers (memory usage high, disk
    # space low) alongside real reachability failures, and counting ALL of
    # them as "downtime" is how a host with a flapping non-availability
    # trigger can show up as near-0% uptime despite never being unreachable.
    # An event with no scope tag at all isn't counted, same as reports.py.
    availability_events = [
        e for e in events
        if is_host_down_event(e)
    ]

    data_warning = monitoring_note
    if truncated_hosts:
        shown = ", ".join(truncated_hosts[:5])
        more = f" and {len(truncated_hosts) - 5} more" if len(truncated_hosts) > 5 else ""
        data_warning = (data_warning + " " if data_warning else "") + (
            f"Very high alert volume on: {shown}{more} -- their downtime/incident "
            f"figures below may be understated (hit the {EVENTS_PER_HOST_MAX:,}-event "
            f"per-host limit). All other hosts' figures are complete."
        )

    # Group downtime per host -- union of each host's problem intervals, not
    # a naive per-event sum (see compute_host_downtime's docstring: a
    # flapping trigger firing thousands of times otherwise inflates a host's
    # downtime past the length of the period itself).
    host_downtime, host_incident_count = compute_host_downtime(availability_events, period_end)

    entries: list[SLAEntry] = []
    for h in hosts:
        host_name = h.get("name", h.get("host", "Unknown"))
        downtime_min = host_downtime.get(host_name, 0)
        incidents = host_incident_count.get(host_name, 0)
        uptime_pct = max(0, 100 - (downtime_min / max(period_minutes, 1) * 100))
        entries.append(SLAEntry(
            host=host_name,
            uptime_pct=round(uptime_pct, 3),
            downtime_minutes=downtime_min,
            incidents=incidents,
            status=_sla_status(uptime_pct),
        ))

    # Overall uptime weighted average
    if entries:
        overall = sum(e.uptime_pct for e in entries) / len(entries)
    else:
        overall = 100.0

    return SLAReport(
        period=period_label,
        overall_uptime=round(overall, 3),
        entries=sorted(entries, key=lambda x: x.uptime_pct),
        data_warning=data_warning,
    )


@router.get("/export")
async def export_sla(
    month: int = Query(None, ge=1, le=12),
    year: int = Query(None, ge=2020, le=2100),
    format: str = Query("pdf", pattern="^(pdf|csv)$"),
    period_type: str = Query("monthly", pattern="^(daily|monthly|yearly)$"),
    day: int = Query(None, ge=1, le=31),
    current_user: User = Depends(get_current_user),
):
    """The SLA page as a file -- same numbers as get_sla(), every host."""
    report = await get_sla(month=month, year=year, current_user=current_user,
                           period_type=period_type, day=day)
    if report.no_data:
        raise HTTPException(status_code=404, detail=f"{report.period}: {report.data_warning}")

    tenant = current_user.tenant
    tenant_name = tenant.name if tenant else "Customer"
    slug = tenant.slug if tenant else "customer"
    period_part = _period_bounds(period_type, day, month, year)[3]
    entries = [e.model_dump() for e in report.entries]

    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["SLA Report", report.period])
        w.writerow(["Customer", tenant_name])
        w.writerow(["Overall uptime %", f"{report.overall_uptime:.3f}"])
        if report.data_warning:
            w.writerow(["WARNING", report.data_warning])
        w.writerow([])
        w.writerow(["Host", "Uptime %", "Downtime (min)", "Incidents", "Status"])
        for e in entries:
            w.writerow([e["host"], f"{e['uptime_pct']:.3f}", e["downtime_minutes"], e["incidents"], e["status"]])
        # BOM so Excel opens it as UTF-8 (host names aren't always ASCII).
        content, media_type = ("\ufeff" + buf.getvalue()).encode("utf-8"), "text/csv"
    else:
        content = generate_sla_pdf(
            tenant_name=tenant_name, period=report.period, overall_uptime=report.overall_uptime,
            sla_entries=entries, company_name=settings.PORTAL_COMPANY_NAME, data_warning=report.data_warning,
        )
        media_type = "application/pdf"

    filename = f"sla_{slug}_{period_type}_{period_part}.{format}"
    return Response(content=content, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})



# ── Ticket SLA (GLPI) ─────────────────────────────────────────────────────────
# GLPI assigns each new ticket a response (TTO) and resolution (TTR) SLA by
# priority (zabbix-glpi-integration/setup_glpi_sla.py); the SLA names start
# with the severity ("Sev 1 - Resolution 2 h"). This report checks every
# ticket opened in the period against its own GLPI deadlines -- time_to_own /
# time_to_resolve, which GLPI already moves out while a ticket is Pending --
# and compares the share that met them with the SOW's adherence targets.

# Customers read severity the way Zabbix raised it. The webhook writes it
# into the ticket body ("<strong>Severity</strong></td><td>High"); tickets
# without that (e.g. raised by hand) fall back to the GLPI priority, using
# webhook_server.py's severity -> priority map in reverse.
SEVERITY_ORDER = ["Disaster", "High", "Average", "Warning", "Information", "Not classified"]
PRIORITY_TO_SEVERITY = {6: "Disaster", 5: "Disaster", 4: "High", 3: "Average", 2: "Warning", 1: "Information"}
_SEVERITY_RE = re.compile(r"<strong>\s*Severity\s*</strong>\s*</td>\s*<td>\s*([^<]+?)\s*<", re.I)


def _zabbix_severity(t: dict) -> str:
    m = _SEVERITY_RE.search(html.unescape(str(t.get("content") or "")))
    if m and m.group(1) in SEVERITY_ORDER:
        return m.group(1)
    return PRIORITY_TO_SEVERITY.get(t.get("priority"), "Average")


def _severity_key(name: str) -> int:
    return SEVERITY_ORDER.index(name) if name in SEVERITY_ORDER else len(SEVERITY_ORDER)


# % of tickets that must meet the SLA, per SLA tier (customer SOW SLA table)
TICKET_SLA_ADHERENCE = {"Sev 1": 99.5, "Sev 2": 99.0, "Sev 3": 98.0,
                        "Request P1": 98.0, "Request P2": 95.0, "Request P3": 90.0, "Request P4": 90.0}
DEFAULT_ADHERENCE = 99.0
TICKET_LIST_MAX = 5000
# An open ticket is "at risk" once this share of its SLA window is used up
AT_RISK_USED = 0.75

GLPI_STATUS = {1: "New", 2: "Assigned", 3: "Planned", 4: "Pending", 5: "Solved", 6: "Closed"}
SLA_STATE_LABEL = {"breached": "Breached", "at_risk": "At risk", "paused": "Paused (Pending)",
                   "on_track": "On track", "met": "Met"}
DEADLINE_STATE_LABEL = {"met": "Met", "breached": "Breached", "due": "Running", "none": "No SLA"}
# Breached first, then what still needs attention, then what is done
SLA_STATE_ORDER = {"breached": 0, "at_risk": 1, "paused": 2, "on_track": 3, "met": 4}


def _glpi_dt(value) -> datetime | None:
    # GLPI dates are local wall-clock strings, same as services/glpi.py assumes
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace(" ", "T"))
    except ValueError:
        return None


def _fmt_dt(value: datetime | None) -> str | None:
    return value.strftime("%d %b %Y %H:%M") if value else None


def _minutes(delta) -> int:
    return int(delta.total_seconds() // 60)


def _sla_part(name: str, word: str) -> str:
    """'Sev 1 - Resolution 2 h' -> '2 h' for word='Resolution'."""
    _, _, rest = name.partition(f"{word} ")
    return rest.strip() or "—"


def _pct(met: int, breached: int) -> float | None:
    done = met + breached
    return round(met / done * 100, 2) if done else None


def _deadline_state(deadline: datetime | None, done_at: datetime | None, now: datetime) -> str:
    if not deadline:
        return "none"
    if done_at:
        return "met" if done_at <= deadline else "breached"
    return "breached" if now > deadline else "due"


async def build_ticket_sla(current_user: User, period_type: str, day, month, year) -> TicketSLAReport:
    period_start, period_end, period_label, _, now = _period_bounds(period_type, day, month, year)
    generated_at = _fmt_dt(now)
    if period_start > now.timestamp():
        return TicketSLAReport(period=period_label, rows=[], total_tickets=0, no_sla_tickets=0,
                               overall_response_pct=None, overall_resolution_pct=None,
                               generated_at=generated_at,
                               data_warning="This period hasn't started yet.", no_data=True)

    entity_id = current_user.tenant.glpi_entity_id if current_user.tenant else 0
    try:
        tickets, truncated = await glpi.get_tickets_since(entity_id, period_start)
    except Exception:
        raise HTTPException(status_code=502, detail="Could not read tickets from GLPI")
    end_dt = datetime.fromtimestamp(period_end)
    try:
        assignees = await glpi.get_ticket_assignees(
            entity_id, datetime.fromtimestamp(period_start).strftime("%Y-%m-%d %H:%M:%S"))
    except Exception:
        assignees = None  # the SLA numbers don't depend on it; say so instead of failing

    rows: dict[str, dict] = {}
    items: list[TicketSLAItem] = []
    no_sla = 0
    for t in tickets:
        opened = _glpi_dt(t.get("date") or t.get("date_creation"))
        if not opened or opened > end_dt:
            continue
        ttr_name, tto_name = t.get("slas_id_ttr"), t.get("slas_id_tto")
        # expand_dropdowns gives SLA names; 0 / "" = no SLA on this ticket
        if not isinstance(ttr_name, str) or not ttr_name:
            no_sla += 1
            continue
        sla_tier = ttr_name.split(" - ")[0].strip()
        severity = _zabbix_severity(t)
        response_sla = _sla_part(tto_name, "Response") if isinstance(tto_name, str) else "—"
        resolution_sla = _sla_part(ttr_name, "Resolution")
        # Keyed with the tier too: a ticket whose priority was changed by hand
        # can sit on another tier than its Zabbix severity normally maps to.
        r = rows.setdefault((severity, sla_tier), {
            "sla_tier": sla_tier, "response_target": response_sla, "resolution_target": resolution_sla,
            "tickets": 0, "rm": 0, "rb": 0, "rp": 0, "sm": 0, "sb": 0, "sp": 0,
        })
        r["tickets"] += 1

        status = t.get("status")
        solved = _glpi_dt(t.get("solvedate")) if status in (5, 6) else None
        # First response = when GLPI marked the ticket taken into account
        # (assignment / first technician action); a ticket solved without
        # that counts its solve time as the response.
        took = _glpi_dt(t.get("takeintoaccountdate")) or solved

        # sla_waiting_duration is Pending time GLPI already added to
        # time_to_resolve; a ticket Pending right now only gets that when it
        # leaves Pending, so push its deadline out by the current wait here.
        paused_s = int(t.get("sla_waiting_duration") or 0)
        tto_deadline = _glpi_dt(t.get("time_to_own"))
        ttr_deadline = _glpi_dt(t.get("time_to_resolve"))
        waiting_since = _glpi_dt(t.get("begin_waiting_date")) if status == 4 else None
        if waiting_since and waiting_since < now:
            paused_s += int((now - waiting_since).total_seconds())
            if ttr_deadline:
                ttr_deadline += now - waiting_since

        resp_state = _deadline_state(tto_deadline, took, now)
        res_state = _deadline_state(ttr_deadline, solved, now)
        for state, met_k, br_k, due_k in ((resp_state, "rm", "rb", "rp"), (res_state, "sm", "sb", "sp")):
            if state == "met": r[met_k] += 1
            elif state == "breached": r[br_k] += 1
            elif state == "due": r[due_k] += 1

        # Late by: furthest past a missed deadline (still counting if open)
        late_by = None
        for state, deadline, done_at in ((resp_state, tto_deadline, took), (res_state, ttr_deadline, solved)):
            if state == "breached":
                late = _minutes((done_at or now) - deadline)
                late_by = late if late_by is None else max(late_by, late)

        # Due in: the next deadline an open ticket is running against
        due_in = None
        active = None
        if not solved:
            if resp_state == "due":
                active = tto_deadline
            elif res_state == "due":
                active = ttr_deadline
            if active:
                due_in = _minutes(active - now)

        if "breached" in (resp_state, res_state):
            sla_state = "breached"
        elif solved:
            sla_state = "met"
        elif status == 4:
            sla_state = "paused"
        elif active and (now - opened) >= (active - opened) * AT_RISK_USED:
            sla_state = "at_risk"
        else:
            sla_state = "on_track"

        last_by = t.get("users_id_lastupdater")
        techs, groups = (assignees or {}).get(int(t.get("id")), ("", ""))
        items.append(TicketSLAItem(
            id=int(t.get("id")),
            title=str(t.get("name") or ""),
            severity=severity,
            sla_tier=sla_tier,
            assigned_to=techs or None,
            assigned_group=groups or None,
            response_sla=response_sla,
            resolution_sla=resolution_sla,
            status=GLPI_STATUS.get(status, "Unknown"),
            opened=_fmt_dt(opened),
            last_updated=_fmt_dt(_glpi_dt(t.get("date_mod"))),
            last_updated_by=last_by if isinstance(last_by, str) and last_by else None,
            response_due=_fmt_dt(tto_deadline),
            responded_at=_fmt_dt(took),
            response_state=resp_state,
            resolution_due=_fmt_dt(ttr_deadline),
            resolved_at=_fmt_dt(solved),
            resolution_state=res_state,
            response_minutes=_minutes(took - opened) if took else None,
            resolution_minutes=_minutes(solved - opened) if solved else None,
            paused_minutes=paused_s // 60,
            due_in_minutes=due_in,
            late_by_minutes=late_by,
            sla_state=sla_state,
        ))

    # Who resolved: the latest solution on each solved ticket. The Zabbix
    # integration writes "Issue Resolved Automatically" when the problem
    # recovers; anything else was solved by the named engineer.
    solved_items = {it.id: it for it in items if it.resolved_at}
    if solved_items:
        try:
            oldest = min(datetime.strptime(it.opened, "%d %b %Y %H:%M") for it in solved_items.values())
            solutions = await glpi.get_ticket_solutions(set(solved_items), oldest.strftime("%Y-%m-%d %H:%M:%S"))
            for tid, sol in solutions.items():
                it = solved_items[tid]
                if "Resolved Automatically" in html.unescape(str(sol.get("content") or "")):
                    it.resolved_by, it.resolved_auto = "Auto-resolved (Zabbix recovery)", True
                elif sol.get("users_id"):
                    it.resolved_by = await glpi.get_user_name(int(sol["users_id"]))
        except Exception:
            warnings_pre = "Could not read ticket solutions from GLPI; Resolved by is blank."
        else:
            warnings_pre = None
    else:
        warnings_pre = None

    out_rows: list[TicketSLARow] = []
    for severity, sla_tier in sorted(rows, key=lambda k: (_severity_key(k[0]), k[1])):
        r = rows[(severity, sla_tier)]
        target = TICKET_SLA_ADHERENCE.get(r["sla_tier"], DEFAULT_ADHERENCE)
        resp_pct, res_pct = _pct(r["rm"], r["rb"]), _pct(r["sm"], r["sb"])
        known = [p for p in (resp_pct, res_pct) if p is not None]
        status = "no_data" if not known else ("met" if all(p >= target for p in known) else "breached")
        out_rows.append(TicketSLARow(
            severity=severity, sla_tier=r["sla_tier"], response_target=r["response_target"], resolution_target=r["resolution_target"],
            adherence_target=target, tickets=r["tickets"],
            response_met=r["rm"], response_breached=r["rb"], response_pending=r["rp"], response_pct=resp_pct,
            resolution_met=r["sm"], resolution_breached=r["sb"], resolution_pending=r["sp"], resolution_pct=res_pct,
            status=status,
        ))

    counts = {k: 0 for k in SLA_STATE_ORDER}
    for it in items:
        counts[it.sla_state] += 1
    items.sort(key=lambda it: (SLA_STATE_ORDER[it.sla_state], -it.id))

    total = sum(r.tickets for r in out_rows)
    warnings = [warnings_pre] if warnings_pre else []
    if assignees is None:
        warnings.append("Could not read ticket assignments from GLPI; Assigned to is blank.")
    if truncated:
        warnings.append("Very high ticket volume: only the newest tickets of this period were read.")
    if len(items) > TICKET_LIST_MAX:
        warnings.append(f"Ticket list shows the first {TICKET_LIST_MAX} of {len(items)} tickets "
                        "(breached and open first).")
        items = items[:TICKET_LIST_MAX]
    try:
        started = _glpi_dt(await glpi.get_sla_start())
    except Exception:
        started = None
    sla_start = started.strftime("%d %b %Y") if started else "the date ticket SLAs were set up"
    if not total:
        warnings.append("No tickets with an SLA were opened in this period. "
                        f"SLAs apply to tickets created from {sla_start} onward.")
    elif no_sla:
        warnings.append(f"Ticket SLA tracking started on {sla_start}. {no_sla} tickets opened in this "
                        f"period before that have no SLA and are not counted, so this report covers "
                        f"{total} ticket{'s' if total != 1 else ''} from {sla_start} onward.")
    return TicketSLAReport(
        period=period_label, rows=out_rows, total_tickets=total, no_sla_tickets=no_sla,
        overall_response_pct=_pct(sum(r.response_met for r in out_rows), sum(r.response_breached for r in out_rows)),
        overall_resolution_pct=_pct(sum(r.resolution_met for r in out_rows), sum(r.resolution_breached for r in out_rows)),
        tickets=items, breached_count=counts["breached"], at_risk_count=counts["at_risk"],
        paused_count=counts["paused"], on_track_count=counts["on_track"], met_count=counts["met"],
        generated_at=generated_at, data_warning=" ".join(warnings) or None, no_data=not total,
    )


@router.get("/tickets", response_model=TicketSLAReport)
async def get_ticket_sla(
    current_user: User = Depends(get_current_user),
    period_type: Annotated[str, Query(pattern="^(daily|monthly|yearly)$")] = "monthly",
    day: Annotated[int | None, Query(ge=1, le=31)] = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    year: Annotated[int | None, Query(ge=2020, le=2100)] = None,
):
    return await build_ticket_sla(current_user, period_type, day, month, year)


@router.get("/tickets/export")
async def export_ticket_sla(
    current_user: User = Depends(get_current_user),
    format: str = Query("pdf", pattern="^(pdf|csv)$"),
    period_type: Annotated[str, Query(pattern="^(daily|monthly|yearly)$")] = "monthly",
    day: Annotated[int | None, Query(ge=1, le=31)] = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    year: Annotated[int | None, Query(ge=2020, le=2100)] = None,
):
    """The Ticket SLA tab as a file -- same numbers as get_ticket_sla()."""
    report = await build_ticket_sla(current_user, period_type, day, month, year)
    if report.no_data:
        raise HTTPException(status_code=404, detail=f"{report.period}: {report.data_warning}")

    tenant = current_user.tenant
    tenant_name = tenant.name if tenant else "Customer"
    slug = tenant.slug if tenant else "customer"
    period_part = _period_bounds(period_type, day, month, year)[3]
    fmt_pct = lambda p: "—" if p is None else f"{p:.2f}"

    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Ticket SLA Report", report.period])
        w.writerow(["Customer", tenant_name])
        w.writerow(["Data as of", report.generated_at])
        w.writerow(["Tickets with SLA", report.total_tickets])
        w.writerow(["Breached / At risk / Paused / On track / Met",
                    f"{report.breached_count} / {report.at_risk_count} / {report.paused_count} / "
                    f"{report.on_track_count} / {report.met_count}"])
        w.writerow(["Overall response met %", fmt_pct(report.overall_response_pct)])
        w.writerow(["Overall resolution met %", fmt_pct(report.overall_resolution_pct)])
        if report.data_warning:
            w.writerow(["WARNING", report.data_warning])
        w.writerow([])
        w.writerow(["Severity", "SLA tier", "Response target", "Resolution target", "Adherence target %", "Tickets",
                    "Response met", "Response breached", "Response pending", "Response met %",
                    "Resolution met", "Resolution breached", "Resolution pending", "Resolution met %", "Status"])
        for r in report.rows:
            w.writerow([r.severity, r.sla_tier, r.response_target, r.resolution_target, r.adherence_target, r.tickets,
                        r.response_met, r.response_breached, r.response_pending, fmt_pct(r.response_pct),
                        r.resolution_met, r.resolution_breached, r.resolution_pending, fmt_pct(r.resolution_pct),
                        r.status])
        w.writerow([])
        w.writerow(["Ticket-wise SLA"])
        w.writerow(["Ticket", "Title", "Severity", "SLA tier", "Response SLA", "Resolution SLA",
                    "Assigned to", "Assigned group", "Ticket status", "SLA state",
                    "Opened", "Last updated", "Last updated by",
                    "Response due", "Responded at", "Response", "Response (min)",
                    "Resolution due", "Resolved at", "Resolved by", "Resolution", "Resolution (min)",
                    "Paused (min)", "Due in (min)", "Late by (min)"])
        opt = lambda v: "" if v is None else v
        for it in report.tickets:
            w.writerow([it.id, it.title, it.severity, it.sla_tier, it.response_sla, it.resolution_sla,
                        it.assigned_to or "Unassigned", opt(it.assigned_group), it.status,
                        SLA_STATE_LABEL[it.sla_state], it.opened, opt(it.last_updated), opt(it.last_updated_by),
                        opt(it.response_due), opt(it.responded_at), DEADLINE_STATE_LABEL[it.response_state], opt(it.response_minutes),
                        opt(it.resolution_due), opt(it.resolved_at), opt(it.resolved_by), DEADLINE_STATE_LABEL[it.resolution_state], opt(it.resolution_minutes),
                        it.paused_minutes, opt(it.due_in_minutes), opt(it.late_by_minutes)])
        content, media_type = ("﻿" + buf.getvalue()).encode("utf-8"), "text/csv"
    else:
        content = generate_ticket_sla_pdf(
            tenant_name=tenant_name, report=report.model_dump(), company_name=settings.PORTAL_COMPANY_NAME,
            at_risk_used=AT_RISK_USED,
        )
        media_type = "application/pdf"

    filename = f"ticket_sla_{slug}_{period_type}_{period_part}.{format}"
    return Response(content=content, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})
