from fastapi import APIRouter, Depends
from models import User
from auth import get_current_user
from services.zabbix import zabbix, categorize_device_type, host_status
from schemas import HostListItem

router = APIRouter(prefix="/api/hosts", tags=["hosts"])


@router.get("", response_model=list[HostListItem])
async def list_hosts(device_type: str | None = None, current_user: User = Depends(get_current_user)):
    """Drill-down list backing the Dashboard's stat cards / Infrastructure
    Overview table "View" links -- same host set and same categorize_device_type()/
    host_status() rules dashboard.py uses to produce those counts, just
    returned as rows instead of aggregated. `device_type=None` returns every
    host (backs the "Total Hosts" card)."""
    tenant = current_user.tenant
    hostgroup = tenant.zabbix_hostgroup if tenant else ""

    try:
        hosts = await zabbix.get_hosts(hostgroup)
    except Exception:
        hosts = []

    try:
        problems = await zabbix.get_active_problems(hostgroup)
    except Exception:
        problems = []

    problem_by_host: dict[str, str] = {}
    for p in problems:
        p_hosts = p.get("hosts", [])
        if p_hosts:
            hname = p_hosts[0].get("name", "")
            if hname and hname not in problem_by_host:
                problem_by_host[hname] = p.get("name", "")

    items: list[HostListItem] = []
    for h in hosts:
        groups = [g["name"] for g in h.get("hostgroups", [])]
        dtype = categorize_device_type(groups)
        if device_type and dtype != device_type:
            continue

        name = h.get("name") or h.get("host", "Unknown")
        ifaces = h.get("interfaces", [])
        host_ip = next((i["ip"] for i in ifaces if i.get("ip")), None)
        status = host_status(h)

        items.append(HostListItem(
            name=name,
            host=h.get("host"),
            ip=host_ip,
            device_type=dtype,
            status=status,
            problem=problem_by_host.get(name) if status == "down" else None,
        ))

    # Down first, then unknown, then up -- surfaces what needs attention.
    order = {"down": 0, "unknown": 1, "up": 2}
    items.sort(key=lambda i: (order.get(i.status, 3), i.name))
    return items
