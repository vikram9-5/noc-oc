from fastapi import APIRouter, Depends, Query
from models import User
from auth import get_current_user
from services.glpi import glpi
from schemas import Ticket, TicketsOverview

router = APIRouter(prefix="/api/tickets", tags=["tickets"])

STATUS_MAP = {1: "New", 2: "Processing (assigned)", 3: "Processing (planned)",
              4: "Pending", 5: "Solved", 6: "Closed"}
PRIORITY_MAP = {1: "Very Low", 2: "Low", 3: "Medium", 4: "High", 5: "Very High", 6: "Major"}


@router.get("/summary", response_model=TicketsOverview)
async def get_tickets_summary(current_user: User = Depends(get_current_user)):
    """Same open/pending/resolved/overdue breakdown the Dashboard's "Tickets
    from GLPI" widget shows (glpi.get_ticket_breakdown, scanning up to 500
    tickets with GLPI's real 4-way status split) -- the Tickets page's own
    summary chips used to instead be computed client-side from whatever
    ≤100-row, possibly status-filtered page happened to be loaded in the
    table, which both undercounted against the true total and used a
    different (2-way open/closed, "Pending" folded into "open") definition.
    The two pages disagreeing on ticket counts was exactly that: two
    different computations, not one, being asked to agree.
    """
    entity_id = current_user.tenant.glpi_entity_id if current_user.tenant else 0
    breakdown = await glpi.get_ticket_breakdown(entity_id)
    return TicketsOverview(**{k: v for k, v in breakdown.items() if k != "total"})


@router.get("", response_model=list[Ticket])
async def get_tickets(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status_filter: str = Query(None, alias="status"),
    current_user: User = Depends(get_current_user),
):
    entity_id = current_user.tenant.glpi_entity_id if current_user.tenant else 0

    # status_filter is applied client-side below (GLPI's plain Ticket listing
    # has no status query param), so it MUST be applied before limit/offset --
    # fetching only the newest `limit` tickets and filtering afterward meant
    # "Open Only" filtered a page almost entirely made of auto-closed
    # Zabbix-integration tickets down to zero, hiding real open tickets that
    # simply weren't in that most-recent slice. Pull a much wider raw window,
    # filter first, then paginate the filtered result.
    try:
        raw_tickets = await glpi.get_tickets(entity_id, limit=1000)
    except Exception:
        return []

    results = []
    for t in raw_tickets:
        status_id = t.get("status", 1)
        priority_id = t.get("priority", 3)
        status_label = STATUS_MAP.get(status_id, "Unknown")

        if status_filter:
            if status_filter == "open" and status_id in [5, 6]:
                continue
            elif status_filter == "closed" and status_id not in [5, 6]:
                continue

        # SLA breach check (simple: if solve delay > 0 and ticket is not closed)
        sla_exceeded = t.get("slalevels_id_ttr", 0) > 0 and status_id not in [5, 6]

        results.append(Ticket(
            id=t.get("id", 0),
            title=t.get("name", "Untitled"),
            status=status_label,
            priority=PRIORITY_MAP.get(priority_id, "Medium"),
            requester=t.get("_users_id_requester_notif", {}).get("alternative_email") if isinstance(t.get("_users_id_requester_notif"), dict) else None,
            technician=None,
            created_at=str(t.get("date_creation", ""))[:16],
            resolved_at=str(t.get("solvedate", ""))[:16] if t.get("solvedate") else None,
            sla_exceeded=sla_exceeded,
        ))

    return results[offset:offset + limit]
