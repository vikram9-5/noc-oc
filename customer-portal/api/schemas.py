from pydantic import BaseModel, EmailStr
from typing import Optional
from datetime import datetime


# ── Auth ──────────────────────────────────────────────────────────────────────
class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    otp: Optional[str] = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: "UserOut"


# ── Tenant ────────────────────────────────────────────────────────────────────
class TenantCreate(BaseModel):
    name: str
    slug: str
    zabbix_hostgroup: str = ""
    glpi_entity_id: int = 0
    report_email: Optional[str] = None
    report_schedule: Optional[str] = None  # "weekly" | "monthly"
    nvr_only: bool = False


class TenantOut(TenantCreate):
    id: int
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True


# ── User ──────────────────────────────────────────────────────────────────────
class UserCreate(BaseModel):
    email: EmailStr
    full_name: str
    password: str
    tenant_id: int
    is_admin: bool = False


class UserOut(BaseModel):
    id: int
    email: str
    full_name: str
    is_admin: bool
    is_active: bool
    tenant_id: int
    tenant: Optional[TenantOut] = None
    last_login: Optional[datetime] = None

    class Config:
        from_attributes = True


TokenResponse.model_rebuild()


# ── Dashboard ─────────────────────────────────────────────────────────────────
class DeviceTypeRow(BaseModel):
    device_type: str
    total: int
    up: int
    down: int
    unknown: int
    up_pct: float


class HostStatusDonut(BaseModel):
    up: int
    down: int
    unreachable: int  # "unknown" availability -- not yet polled, or agent config issue
    maintenance: int = 0  # host has an active Zabbix maintenance window -- excluded from up/down/unreachable above


class DownHost(BaseModel):
    name: str
    ip: Optional[str] = None
    device_type: str
    problem: Optional[str] = None


class HostListItem(BaseModel):
    name: str
    host: Optional[str] = None  # Zabbix technical name = the VictoriaMetrics "host" label
    ip: Optional[str] = None
    device_type: str
    status: str  # "up" | "down" | "unknown"
    problem: Optional[str] = None


class ResourceGauge(BaseModel):
    label: str
    value: Optional[float] = None  # None = no data yet (see vm.py comments), not 0
    unit: str = "%"  # "%" renders as a 0-100 ring; anything else (e.g. "Mbps") renders as a plain rate


class AppStatus(BaseModel):
    name: str
    status: str  # "up" | "down"
    response_ms: int


class WebsiteStatus(BaseModel):
    name: str
    status: str  # "up" | "down" | "unknown"
    response_code: Optional[int] = None
    response_ms: Optional[int] = None
    cert_days_left: Optional[float] = None
    cert_status: str = "unknown"  # "valid" | "expiring_soon" | "expired" | "unknown"


class TicketsOverview(BaseModel):
    open: int
    pending: int
    resolved: int
    overdue: int


class AlertSeverityCounts(BaseModel):
    critical: int
    high: int
    warning: int
    info: int


class SLARow(BaseModel):
    name: str
    target: float
    achieved: float
    status: str  # "achieved" | "at_risk" | "breached"


class WANLink(BaseModel):
    site: str
    link_name: str
    status: str  # "up" | "down" | "no_traffic" | "unknown" -- "no_traffic" = interface
    # operationally up but in+out both under {$WAN.NOTRAFFIC.BPS} for 5 min;
    # device-level-only rows (no per-port data) never report "no_traffic"
    latency_ms: Optional[float] = None
    packet_loss_pct: Optional[float] = None
    bandwidth_in_mbps: Optional[float] = None  # None = no interface-level data for this device (ICMP-only)
    bandwidth_out_mbps: Optional[float] = None
    capacity_mbps: Optional[float] = None  # contracted ISP bandwidth ({$WAN.CAPACITY.MBPS:"<port>"}), else port speed
    capacity_source: Optional[str] = None  # "contract" | "port" | None (unknown -- no utilization %)
    utilization_pct: Optional[float] = None
    high_utilization: bool = False  # utilization_pct >= {$WAN.UTIL.WARN}
    errors_in: Optional[float] = None  # packets/sec
    errors_out: Optional[float] = None
    discards_in: Optional[float] = None
    discards_out: Optional[float] = None
    trend_in_mbps: list[float] = []  # last hour, oldest first
    trend_out_mbps: list[float] = []


class InternetCheck(BaseModel):
    target: str  # public IP pinged from the Zabbix server, e.g. 8.8.8.8
    status: str  # "up" | "down" | "unknown"
    latency_ms: Optional[float] = None
    packet_loss_pct: Optional[float] = None


class DashboardStats(BaseModel):
    total_hosts: int
    hosts_up: int
    hosts_down: int
    active_problems: int
    open_tickets: int
    sla_month: float
    last_incident: Optional[str] = None

    device_types: list[DeviceTypeRow] = []
    host_status: HostStatusDonut
    top_down_hosts: list[DownHost] = []
    resource_utilization: list[ResourceGauge] = []
    app_overview: list[AppStatus] = []
    websites: list[WebsiteStatus] = []
    tickets_overview: TicketsOverview
    alert_severity: AlertSeverityCounts
    sla_performance: list[SLARow] = []
    wan_links: list[WANLink] = []
    internet_checks: list[InternetCheck] = []
    sla_data_warning: Optional[str] = None  # set when the SLA-month event query hit its cap -- see routers/dashboard.py
    generated_at: str


# ── Incidents ─────────────────────────────────────────────────────────────────
class Incident(BaseModel):
    id: str
    host: str
    problem: str
    severity: str
    severity_level: int
    started_at: str
    resolved_at: Optional[str] = None
    resolved_by: Optional[str] = None      # engineer who added the solution, or the Zabbix auto-recovery
    resolved_auto: bool = False            # closed by Zabbix recovery, not by a person
    duration: Optional[str] = None
    status: str  # "open" | "resolved"
    occurrences: int = 1  # how many times this exact (host, problem) flapped within the queried window


# ── Tickets ───────────────────────────────────────────────────────────────────
class Ticket(BaseModel):
    id: int
    title: str
    status: str
    priority: str
    requester: Optional[str] = None
    technician: Optional[str] = None
    created_at: str
    resolved_at: Optional[str] = None
    resolved_by: Optional[str] = None      # engineer who added the solution, or the Zabbix auto-recovery
    resolved_auto: bool = False            # closed by Zabbix recovery, not by a person
    sla_exceeded: bool = False


# ── Metrics ───────────────────────────────────────────────────────────────────
class MetricPoint(BaseModel):
    timestamp: int
    value: float


class MetricSeries(BaseModel):
    metric: str
    host: str
    data: list[MetricPoint]


# ── RCA ───────────────────────────────────────────────────────────────────────
class RCAProblem(BaseModel):
    id: str
    host: str
    problem: str
    started_at: str


class RCAGroup(BaseModel):
    cause: RCAProblem
    symptoms: list[RCAProblem]
    # Supporting evidence: the cause host's ICMP packet-loss % over the
    # incident window, from VictoriaMetrics -- lets the NOC see the actual
    # metric spike behind the RCA claim, not just take the grouping on faith.
    evidence: list[MetricPoint] = []
    evidence_metric: str = "ICMP packet loss %"


# ── SLA ───────────────────────────────────────────────────────────────────────
class SLAEntry(BaseModel):
    host: str
    uptime_pct: float
    downtime_minutes: int
    incidents: int
    status: str  # "excellent" | "good" | "warning" | "critical"


class SLAReport(BaseModel):
    period: str
    overall_uptime: float
    entries: list[SLAEntry]
    data_warning: Optional[str] = None  # set when the event query hit its cap -- see routers/sla.py
    no_data: bool = False  # period is entirely before monitoring began -- see clamp_to_monitoring()


# Ticket SLA (GLPI response / resolution adherence per severity) -- see routers/sla.py
class TicketSLARow(BaseModel):
    severity: str                  # Zabbix severity: Disaster / High / Average / Warning / Information
    sla_tier: str                  # SOW tier the SLA comes from: "Sev 1" ...
    response_target: str           # e.g. "15 min"
    resolution_target: str         # e.g. "2 h"
    adherence_target: float        # % of tickets that must meet the SLA
    tickets: int
    response_met: int
    response_breached: int
    response_pending: int          # still open, deadline not reached yet
    response_pct: Optional[float]  # None = no ticket finished yet
    resolution_met: int
    resolution_breached: int
    resolution_pending: int
    resolution_pct: Optional[float]
    status: str                    # "met" | "breached" | "no_data"


class TicketSLAItem(BaseModel):
    """One ticket of the period with its own SLA deadlines and where it stands."""
    id: int
    title: str
    severity: str                  # Zabbix severity: Disaster / High / Average / Warning / Information
    sla_tier: str                  # "Sev 1" ...
    assigned_to: Optional[str] = None      # technician(s); None = unassigned
    assigned_group: Optional[str] = None
    response_sla: str              # e.g. "15 min"
    resolution_sla: str            # e.g. "4 h"
    status: str                    # GLPI status: New / Assigned / Planned / Pending / Solved / Closed
    opened: str
    last_updated: Optional[str] = None
    last_updated_by: Optional[str] = None
    response_due: Optional[str] = None
    responded_at: Optional[str] = None
    response_state: str            # "met" | "breached" | "due" | "none"
    resolution_due: Optional[str] = None
    resolved_at: Optional[str] = None
    resolved_by: Optional[str] = None      # engineer who added the solution, or the Zabbix auto-recovery
    resolved_auto: bool = False            # closed by Zabbix recovery, not by a person
    resolution_state: str          # "met" | "breached" | "due" | "none"
    response_minutes: Optional[int] = None
    resolution_minutes: Optional[int] = None
    paused_minutes: int = 0        # time on Pending, not counted against the SLA
    due_in_minutes: Optional[int] = None   # open tickets: until the next deadline (< 0 = overdue)
    late_by_minutes: Optional[int] = None  # breached tickets: how far past the deadline
    sla_state: str                 # "breached" | "at_risk" | "paused" | "on_track" | "met"


class TicketSLAReport(BaseModel):
    period: str
    rows: list[TicketSLARow]
    total_tickets: int             # tickets with an SLA opened in the period
    no_sla_tickets: int            # tickets opened in the period without an SLA
    overall_response_pct: Optional[float]
    overall_resolution_pct: Optional[float]
    tickets: list[TicketSLAItem] = []
    breached_count: int = 0
    at_risk_count: int = 0
    paused_count: int = 0
    on_track_count: int = 0
    met_count: int = 0
    generated_at: Optional[str] = None
    data_warning: Optional[str] = None
    no_data: bool = False
