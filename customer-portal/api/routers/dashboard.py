import csv
import io
from datetime import datetime
from fastapi import APIRouter, Depends, Response
from config import settings
from services.pdf_gen import generate_nvr_pdf, _fmt_uptime
from models import User
from auth import get_current_user
from services.zabbix import is_host_down_event, zabbix, categorize_device_type, host_status, compute_host_downtime, get_nvr_status
from services.glpi import glpi
from services.vm import vm
from services.health import get_application_overview
from schemas import (
    DashboardStats, DeviceTypeRow, HostStatusDonut, DownHost,
    ResourceGauge, TicketsOverview, AlertSeverityCounts, SLARow, WebsiteStatus, WANLink, InternetCheck,
)

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

SEVERITY_LABELS = {"0": "info", "1": "info", "2": "warning", "3": "warning", "4": "high", "5": "critical"}


def _sla_status(achieved: float, target: float) -> str:
    if achieved >= target:
        return "achieved"
    if achieved >= target - 1.0:
        return "at_risk"
    return "breached"


@router.get("", response_model=DashboardStats)
async def get_dashboard(current_user: User = Depends(get_current_user)):
    tenant = current_user.tenant
    hostgroup = tenant.zabbix_hostgroup if tenant else ""
    entity_id = tenant.glpi_entity_id if tenant else 0

    # ── Zabbix: hosts, categorized by device type + up/down status ─────────
    try:
        hosts = await zabbix.get_hosts(hostgroup)
    except Exception:
        hosts = []

    device_type_counts: dict[str, dict] = {}
    down_hosts: list[DownHost] = []
    hosts_up = hosts_down = hosts_unknown = hosts_maintenance = 0

    for h in hosts:
        groups = [g["name"] for g in h.get("hostgroups", [])]
        dtype = categorize_device_type(groups)
        status = host_status(h)

        row = device_type_counts.setdefault(dtype, {"total": 0, "up": 0, "down": 0, "unknown": 0})
        row["total"] += 1

        # A host actively in maintenance is expected to be flaky/down --
        # Zabbix still reports its real interface status, but for the
        # top-level "host status" donut it's counted separately rather than
        # as a false "down" alarm. It still counts toward its device-type
        # row's up/down/unknown split below (that table isn't maintenance-aware).
        in_maintenance = h.get("maintenance_status") == "1"

        if status == "up":
            row["up"] += 1
        elif status == "down":
            row["down"] += 1
        else:
            row["unknown"] += 1

        if in_maintenance:
            hosts_maintenance += 1
        elif status == "up":
            hosts_up += 1
        elif status == "down":
            hosts_down += 1
            ifaces = h.get("interfaces", [])
            host_ip = next((i["ip"] for i in ifaces if i.get("ip")), None)
            down_hosts.append(DownHost(
                name=h.get("name") or h.get("host", "Unknown"),
                ip=host_ip,
                device_type=dtype,
            ))
        else:
            hosts_unknown += 1

    device_types = [
        DeviceTypeRow(
            device_type=dtype, total=c["total"], up=c["up"], down=c["down"], unknown=c["unknown"],
            # % of hosts with a KNOWN status that are up -- excludes unmonitored/
            # unpolled hosts from the denominator so they don't drag this to 0%
            # and make a device type look "down" when it's actually just unpolled.
            up_pct=round((c["up"] / (c["up"] + c["down"])) * 100, 2) if (c["up"] + c["down"]) else 0.0,
        )
        for dtype, c in sorted(device_type_counts.items(), key=lambda kv: -kv[1]["total"])
    ]

    host_status_donut = HostStatusDonut(up=hosts_up, down=hosts_down, unreachable=hosts_unknown, maintenance=hosts_maintenance)

    # ── Zabbix: active problems, severity breakdown, top-5 down hosts' cause
    try:
        problems = await zabbix.get_active_problems(hostgroup)
    except Exception:
        problems = []

    alert_counts = {"critical": 0, "high": 0, "warning": 0, "info": 0}
    problem_by_host: dict[str, str] = {}
    for p in problems:
        label = SEVERITY_LABELS.get(str(p.get("severity", "0")), "info")
        alert_counts[label] += 1
        p_hosts = p.get("hosts", [])
        if p_hosts:
            hname = p_hosts[0].get("name", "")
            if hname and hname not in problem_by_host:
                problem_by_host[hname] = p.get("name", "")

    for dh in down_hosts:
        dh.problem = problem_by_host.get(dh.name)
    top_down_hosts = down_hosts[:5]

    last_incident = problems[0].get("name") if problems else None

    # ── GLPI: ticket breakdown ──────────────────────────────────────────────
    try:
        ticket_breakdown = await glpi.get_ticket_breakdown(entity_id)
    except Exception:
        ticket_breakdown = {"open": 0, "pending": 0, "resolved": 0, "overdue": 0, "total": 0}

    # ── SLA this month (quick calc, same method as routers/sla.py) ─────────
    # Local (server/IST) time, not UTC -- see routers/incidents.py's _fmt_ts
    # comment. UTC here meant "this month" briefly read the wrong month for
    # ~5.5h after midnight IST, and month_start marked a UTC calendar month
    # (~5.5h into the IST 1st), silently excluding any downtime in that gap
    # from the "SLA this month" figure.
    now = datetime.now()
    month_start = int(datetime(now.year, now.month, 1).timestamp())
    month_end = int(now.timestamp())
    period_minutes = (month_end - month_start) / 60

    EVENTS_MAX = 5000  # must match get_events_window()'s own default -- see the truncation check below
    sla_data_warning = None
    try:
        # get_events_window (not get_events): month_end is int(now) here,
        # which drifts every second, so a plain exact-match cache would
        # never hit -- this instead serves the last known result instantly
        # and refreshes it in the background (see its docstring).
        events = await zabbix.get_events_window(hostgroup, "dashboard-month", month_start, month_end, max_events=EVENTS_MAX)
        if len(events) >= EVENTS_MAX:
            sla_data_warning = (
                f"High alert volume this month means the SLA figure below may be "
                f"understated (hit the {EVENTS_MAX:,}-event query limit) -- see Reports for details."
            )
        # Per-host downtime, THEN average the per-host uptime %s -- summing
        # raw downtime seconds across every host into one bucket (the old
        # code here) double- and triple-counts simultaneous outages: 3 hosts
        # down for the same 10 minutes adds 30 minutes to one shared total,
        # so with enough hosts/overlap the sum blows past period_minutes and
        # the whole month floors at 0% even on a good month. Match the
        # correctly-computed per-host method routers/sla.py already uses --
        # which itself takes the UNION of each host's problem intervals
        # (compute_host_downtime), not a per-event sum: a single flapping
        # trigger re-firing thousands of times a day (see incidents.py's
        # docstring) otherwise inflates one host's downtime past the length
        # of the period itself, the same double-counting bug this comment
        # already fixed once for the across-host case.
        #
        # Only scope=availability events count as downtime, same as
        # routers/sla.py and routers/reports.py -- otherwise a flapping
        # non-availability trigger (memory/disk/capacity) drags this figure
        # down for a host that was never actually unreachable. Kept on
        # get_events_window() (not switched to get_events_per_host() like
        # sla.py/reports.py) so the dashboard keeps its cached/stale-while-
        # revalidate read on every page load instead of hitting Zabbix fresh
        # per host each time; the per-host event-crowding issue that fixes
        # is a smaller residual risk here since filtering to scope=
        # availability already drops most of the noisy non-availability
        # flapping that caused it.
        availability_events = [
            e for e in events
            if e.get("value") == "1"
            and is_host_down_event(e)
        ]
        host_downtime_min, _ = compute_host_downtime(availability_events, month_end)

        if hosts:
            per_host_uptime = [
                max(0, 100 - (host_downtime_min.get(h.get("name") or h.get("host", "Unknown"), 0) / max(period_minutes, 1) * 100))
                for h in hosts
            ]
            sla_month = sum(per_host_uptime) / len(per_host_uptime)
        else:
            sla_month = 100.0
    except Exception:
        sla_month = 100.0

    # SLA performance table: overall + per major device-type category, each
    # against the same target for now (99.9%) -- tune per-category targets
    # in .env later if you want e.g. a looser target for storage.
    sla_target = 99.9
    sla_performance = [SLARow(
        name="Overall Availability", target=sla_target, achieved=round(sla_month, 2),
        status=_sla_status(sla_month, sla_target),
    )]
    for row in device_types:
        if row.total == 0:
            continue
        sla_performance.append(SLARow(
            name=f"{row.device_type} Availability", target=sla_target, achieved=row.up_pct,
            status=_sla_status(row.up_pct, sla_target),
        ))

    # ── VictoriaMetrics: resource utilization gauges (graceful "no data") ──
    try:
        cpu, mem, disk, net = await vm.get_cpu_gauge(), await vm.get_memory_gauge(), \
            await vm.get_disk_gauge(), await vm.get_network_gauge()
    except Exception:
        cpu = mem = disk = net = None

    resource_utilization = [
        ResourceGauge(label="CPU Usage", value=round(cpu, 1) if cpu is not None else None),
        ResourceGauge(label="Memory Usage", value=round(mem, 1) if mem is not None else None),
        ResourceGauge(label="Disk Usage", value=round(disk, 1) if disk is not None else None),
        ResourceGauge(label="Network Usage", value=round(net, 1) if net is not None else None, unit="Mbps"),
    ]

    # ── Application self-health (Zabbix/GLPI/Grafana/VictoriaMetrics/Portal)
    try:
        app_overview = await get_application_overview()
    except Exception:
        app_overview = []

    # ── Website/application monitoring (uptime + SSL cert), e.g. sysnetglobal.com
    try:
        websites = [WebsiteStatus(**w) for w in await vm.get_websites()]
    except Exception:
        websites = []

    # ── ISP/WAN link monitoring -- edge firewall uplinks (see WAN_LINKS_CONFIG)
    try:
        wan_links = [WANLink(**w) for w in await zabbix.get_wan_links()]
    except Exception:
        wan_links = []

    try:
        internet_checks = [InternetCheck(**c) for c in await zabbix.get_internet_checks()]
    except Exception:
        internet_checks = []

    return DashboardStats(
        total_hosts=len(hosts),
        hosts_up=hosts_up,
        hosts_down=hosts_down,
        active_problems=len(problems),
        open_tickets=ticket_breakdown.get("open", 0),
        sla_month=round(sla_month, 2),
        last_incident=last_incident,
        device_types=device_types,
        host_status=host_status_donut,
        top_down_hosts=top_down_hosts,
        resource_utilization=resource_utilization,
        app_overview=app_overview,
        websites=websites,
        tickets_overview=TicketsOverview(**{k: v for k, v in ticket_breakdown.items() if k != "total"}),
        alert_severity=AlertSeverityCounts(**alert_counts),
        sla_performance=sla_performance,
        wan_links=wan_links,
        internet_checks=internet_checks,
        sla_data_warning=sla_data_warning,
        generated_at=now.isoformat(),
    )


@router.get("/nvr")
async def get_nvr_dashboard(current_user: User = Depends(get_current_user)):
    """CCTV/NVR table for the dashboard -- separate endpoint so the main
    dashboard call isn't slowed by the per-channel item fetch."""
    tenant = current_user.tenant
    hostgroup = tenant.zabbix_hostgroup if tenant else ""
    try:
        return await get_nvr_status(hostgroup)
    except Exception:
        return []


@router.get("/nvr/pdf")
async def get_nvr_pdf(current_user: User = Depends(get_current_user)):
    tenant = current_user.tenant
    hostgroup = tenant.zabbix_hostgroup if tenant else ""
    rows = await get_nvr_status(hostgroup)
    pdf = generate_nvr_pdf(rows, tenant.name if tenant else "All", settings.PORTAL_COMPANY_NAME)
    fname = f"nvr_status_{datetime.now().strftime('%Y-%m-%d_%H%M')}.pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


def _build_nvr_csv(rows: list[dict], tenant_name: str) -> bytes:
    """CSV counterpart to generate_nvr_pdf(): the per-NVR table, then every
    offline / not-recording camera, stacked like the reports CSV."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["CCTV / NVR Status Report"])
    w.writerow(["Customer", tenant_name])
    w.writerow(["Generated At", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    w.writerow([])

    w.writerow(["NVR", "Status", "Uptime", "Uptime (seconds)", "Cameras", "Online", "Offline",
                "Recording", "Not Recording", "HDD"])
    for r in rows:
        if r["state"] != "ok":
            label = "Login failed" if r["state"] == "auth_failed" else ("Port closed" if r.get("ping") else "Unreachable")
            w.writerow([r["name"], label, "", "", "", "", "", "", "", ""])
            continue
        ch, rec = r["channels_total"], r["recording_total"]
        w.writerow([
            r["name"], "OK", _fmt_uptime(r["uptime_seconds"]),
            r["uptime_seconds"] if r["uptime_seconds"] is not None else "",
            ch or "", r["channels_online"] if ch else "", ch - r["channels_online"] if ch else "",
            r["recording_active"] if rec else "", rec - r["recording_active"] if rec else "",
            ", ".join("OK" if x == "ok" else x for x in r["hdd"]),
        ])

    problems = [(r["name"], c) for r in rows if r["state"] == "ok" for c in r.get("cameras", [])
                if c["online"] is False or c["recording"] is False]
    if problems:
        w.writerow([])
        w.writerow([f"Cameras offline / not recording ({len(problems)})"])
        w.writerow(["NVR", "Channel", "Camera", "Status", "Recording"])
        for name, c in problems:
            w.writerow([name, c["channel"], c["name"],
                        "Online" if c["online"] else "Offline" if c["online"] is False else "No data",
                        "Recording" if c["recording"] else "Not recording" if c["recording"] is False else "No data"])
    return buf.getvalue().encode("utf-8-sig")  # BOM so Excel opens UTF-8 camera names without mangling them


@router.get("/nvr/csv")
async def get_nvr_csv(current_user: User = Depends(get_current_user)):
    tenant = current_user.tenant
    hostgroup = tenant.zabbix_hostgroup if tenant else ""
    rows = await get_nvr_status(hostgroup)
    data = _build_nvr_csv(rows, tenant.name if tenant else "All")
    fname = f"nvr_status_{datetime.now().strftime('%Y-%m-%d_%H%M')}.csv"
    return Response(data, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})
