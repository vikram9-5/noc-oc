"""
Pushes a compact SLA/incidents/tickets summary card for each active tenant
into a Microsoft Teams channel. The customer-portal itself only serves
reports on-demand behind a customer login (see routers/reports.py) -- this
is what puts the same numbers in front of the ops team on a schedule
without anyone opening the portal.

One-time Teams setup (Microsoft retired the old "Incoming Webhook"
connector -- this is the current replacement):
  Teams channel -> "..." -> Workflows -> search "Post to a channel when a
  webhook request is received" -> pick this channel -> Create. Copy the
  URL it gives you into TEAMS_WEBHOOK_URL in .env, then run
  `docker compose up -d customer-portal-api` to pick it up.

Cron (runs inside the API container, which already has DB/Zabbix/GLPI
access -- same pattern as the existing glpi-webhook cron job in crontab):
  30 9,16 * * * docker exec customer-portal-api python /app/send_team_report.py >> /var/log/teams-report.log 2>&1
"""
import asyncio
import os
import sys
import time

import httpx
from sqlalchemy import select

from database import get_db, init_db
from models import Tenant
from routers.reports import build_tenant_report, sign_report_link

TEAMS_WEBHOOK_URL = os.environ.get("TEAMS_WEBHOOK_URL", "").strip()
SERVER_IP = os.environ.get("SERVER_IP", "localhost")
# Comma-separated tenant names to leave out of the Teams card (case-insensitive)
EXCLUDE_TENANTS = {
    n.strip().lower()
    for n in os.environ.get("TEAMS_REPORT_EXCLUDE_TENANTS", "").split(",")
    if n.strip()
}
LINK_VALID_SECONDS = 8 * 3600  # link posted at 9:30/16:30 stays valid through the work day


def _status_emoji(uptime_pct) -> str:
    if uptime_pct is None or uptime_pct >= 99.9:
        return "✅"
    if uptime_pct >= 99:
        return "\U0001F7E1"
    return "\U0001F534"


def _build_card(tenant_name: str, summary: dict, download_url: str) -> dict:
    uptime = summary.get("overall_uptime")
    tickets_total = summary.get("tickets_total", 0)
    tickets_open = tickets_total - summary.get("tickets_resolved", 0)

    facts = [
        {"title": "Uptime", "value": f"{uptime}%" if uptime is not None else "—"},
        {"title": "Incidents", "value": str(summary.get("total_incidents", 0))},
        {"title": "Tickets (open/total)", "value": f"{tickets_open}/{tickets_total}"},
        {"title": "Avg resolve time", "value": summary.get("avg_resolve") or "—"},
    ]
    if summary.get("worst_host"):
        facts.append({
            "title": "Needs attention",
            "value": f"{summary['worst_host']} ({summary.get('worst_host_uptime')}%)",
        })

    body = [
        {
            "type": "TextBlock",
            "text": f"{_status_emoji(uptime)} {tenant_name} -- SLA status (as of now)",
            "weight": "Bolder",
            "size": "Medium",
        },
    ]
    # Same AI paragraph as the PDF's Executive Summary (build_tenant_report
    # puts it in `summary`); absent when the local LLM was off or busy.
    if summary.get("ai_summary"):
        body.append({"type": "TextBlock", "text": summary["ai_summary"], "wrap": True, "spacing": "Small"})
    body.append({"type": "FactSet", "facts": facts})

    # This specific Power Automate flow's "If" step branches on
    # variables('Body')?['attachments'] (must be lowercase "attachments" to
    # match this key -- the flow had a capitalization bug on this check that
    # made it always take the "else" text-dump branch instead of looping
    # attachments and posting each one's real Adaptive Card via
    # PostCardToConversation; fixed on the flow side). So: send the classic
    # attachments-array envelope, not a bare card.
    return {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "type": "AdaptiveCard",
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "version": "1.4",
                "body": body,
                "actions": [{
                    "type": "Action.OpenUrl",
                    "title": "View full report (PDF)",
                    "url": download_url,
                }],
            },
        }],
    }


async def main():
    if not TEAMS_WEBHOOK_URL:
        print("TEAMS_WEBHOOK_URL not set in .env -- skipping team report push", file=sys.stderr)
        return

    await init_db()
    async for db in get_db():
        result = await db.execute(select(Tenant).where(Tenant.is_active.is_(True)))
        tenants = [t for t in result.scalars().all() if t.name.lower() not in EXCLUDE_TENANTS]
        break

    async with httpx.AsyncClient(timeout=30) as client:
        for tenant in tenants:
            try:
                _content, _filename, _media_type, summary = await build_tenant_report(
                    tenant, "daily", "pdf"
                )
                exp = int(time.time()) + LINK_VALID_SECONDS
                sig = sign_report_link(tenant.id, "daily", "pdf", None, None, None, exp)
                download_url = (
                    f"https://{SERVER_IP}/api/reports/download"
                    f"?tenant_id={tenant.id}&period_type=daily&format=pdf&exp={exp}&sig={sig}"
                )
                card = _build_card(tenant.name, summary, download_url)
                resp = await client.post(TEAMS_WEBHOOK_URL, json=card)
                resp.raise_for_status()
                print(f"Posted report for tenant '{tenant.name}' to Teams")
            except Exception as exc:
                print(f"Failed to post report for tenant '{tenant.name}': {exc}", file=sys.stderr)


if __name__ == "__main__":
    asyncio.run(main())
