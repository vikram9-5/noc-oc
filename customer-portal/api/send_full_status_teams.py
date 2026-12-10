"""
Posts host status + website uptime + ISP/WAN link + CCTV/NVR status to the Teams
channel via TEAMS_WEBHOOK_URL, using the same lowercase-"attachments"
Adaptive Card envelope as send_team_report.py (see that file's docstring
for why the casing matters to the Power Automate flow).

The "View full snapshot" button links to this API's own /api/snapshot page
(routers/snapshot.py) -- NOT a claude.ai Artifact link. Artifacts are
private-by-default and always require the viewer to log into their own
Claude account, so a link like that posted to a shared Teams channel just
prompts everyone who clicks it to sign in. /api/snapshot has no such
requirement (see that router's docstring) -- same "signed/public link, not
a login-gated one" reasoning as reports.py's /download endpoint.

Not on a schedule (no crontab entry) -- run manually via:
  docker exec customer-portal-api python /app/send_full_status_teams.py
Add a crontab line like send_team_report.py's if you want this posted
automatically on a schedule too.
"""
import asyncio
import os
import sys

import httpx

from services.zabbix import zabbix, categorize_device_type, host_status, get_nvr_status
from routers.snapshot import HDD_OK
from services.vm import vm

TEAMS_WEBHOOK_URL = os.environ.get("TEAMS_WEBHOOK_URL", "").strip()
SERVER_IP = os.environ.get("SERVER_IP", "localhost")
SNAPSHOT_URL = f"https://{SERVER_IP}/api/snapshot"


async def main():
    if not TEAMS_WEBHOOK_URL:
        print("TEAMS_WEBHOOK_URL not set", file=sys.stderr)
        return

    # ---- hosts ----
    hosts = await zabbix.get_hosts("")
    up = down = unknown = maint = 0
    down_hosts = []
    for h in hosts:
        name = h.get("name") or h.get("host", "Unknown")
        groups = [g["name"] for g in h.get("hostgroups", [])]
        dtype = categorize_device_type(groups)
        status = host_status(h)
        in_maint = h.get("maintenance_status") == "1"
        ifaces = h.get("interfaces", [])
        ip = next((i["ip"] for i in ifaces if i.get("ip")), None)
        if in_maint:
            maint += 1
        elif status == "up":
            up += 1
        elif status == "down":
            down += 1
            down_hosts.append((name, ip, dtype))
        else:
            unknown += 1
    total = len(hosts)

    # ---- websites ----
    try:
        sites = await vm.get_websites()
    except Exception:
        sites = []
    sites_up = sum(1 for s in sites if s.get("status") == "up")
    sites_down = [s for s in sites if s.get("status") != "up"]

    # ---- WAN / ISP links ----
    try:
        wan_links = await zabbix.get_wan_links()
    except Exception:
        wan_links = []
    wan_ok = sum(1 for w in wan_links if w.get("status") == "up")
    wan_issues = [w for w in wan_links if w.get("status") != "up"]

    host_emoji = "✅" if down == 0 else "\U0001F534"
    site_emoji = "✅" if not sites_down else "\U0001F534"
    wan_emoji = "✅" if not wan_issues else "⚠️"

    body = [
        {
            "type": "TextBlock",
            "text": "\U0001F5A5️ Customer Reporting Portal -- Full Status",
            "weight": "Bolder",
            "size": "Medium",
        },
        {
            "type": "TextBlock",
            "text": f"{host_emoji} **Hosts** -- {up}/{total} up, {down} down, {unknown} unknown, {maint} in maintenance",
            "wrap": True,
            "spacing": "Medium",
        },
    ]

    if down_hosts:
        lines = "\n".join(f"- **{n}** ({ip or 'no IP'}) -- {dtype}" for n, ip, dtype in down_hosts)
        body.append({"type": "TextBlock", "text": lines, "wrap": True, "spacing": "Small"})

    body.append({
        "type": "TextBlock",
        "text": f"{site_emoji} **Websites** -- {sites_up}/{len(sites)} up",
        "wrap": True,
        "spacing": "Medium",
    })
    if sites_down:
        lines = "\n".join(f"- **{s.get('name')}** -- {s.get('status')}" for s in sites_down)
        body.append({"type": "TextBlock", "text": lines, "wrap": True, "spacing": "Small"})
    else:
        cert_watch = [s for s in sites if s.get("cert_days_left") is not None and s["cert_days_left"] < 45]
        if cert_watch:
            lines = "\n".join(f"- **{s['name']}** -- cert expires in {s['cert_days_left']:.0f}d" for s in cert_watch)
            body.append({"type": "TextBlock", "text": f"SSL renewing soon:\n{lines}", "wrap": True, "spacing": "Small"})

    body.append({
        "type": "TextBlock",
        "text": f"{wan_emoji} **ISP / WAN links** -- {wan_ok}/{len(wan_links)} up",
        "wrap": True,
        "spacing": "Medium",
    })
    if wan_issues:
        lines = "\n".join(
            f"- **{w.get('link_name')}** ({w.get('site')}) -- {w.get('status')}"
            + (f", {w['packet_loss_pct']}% loss" if w.get("packet_loss_pct") is not None else "")
            for w in wan_issues
        )
        body.append({"type": "TextBlock", "text": lines, "wrap": True, "spacing": "Small"})

    # ---- CCTV / NVR (same data as the dashboard's CCTV / NVR Status card) ----
    try:
        nvrs = await get_nvr_status("")
    except Exception:
        nvrs = []
    if nvrs:
        nvr_ok = [n for n in nvrs if n["state"] == "ok"]
        # Same rules as the snapshot page (routers/snapshot.py): idle/sleep HDDs
        # are healthy, a camera with no online value counts as needing attention.
        nvr_attention = [n for n in nvr_ok if n["channels_online"] < n["channels_total"]
                         or n["recording_active"] < n["recording_total"]
                         or not n["hdd"] or any(x not in HDD_OK for x in n["hdd"])
                         or any(c.get("online") is None for c in n.get("cameras", []))]
        nvr_nodata = [n for n in nvrs if n["state"] != "ok"]
        healthy = len(nvr_ok) - len(nvr_attention)
        nvr_emoji = "\u2705" if healthy == len(nvrs) else "\u26a0\ufe0f"
        body.append({
            "type": "TextBlock",
            "text": f"{nvr_emoji} **CCTV / NVR** -- {healthy}/{len(nvrs)} healthy"
                    + (f", {len(nvr_attention)} need attention" if nvr_attention else "")
                    + (f", {len(nvr_nodata)} no data" if nvr_nodata else ""),
            "wrap": True,
            "spacing": "Medium",
        })
        if nvr_attention:
            lines = "\n".join(
                f"- **{n['name']}** -- online {n['channels_online']}/{n['channels_total']}, "
                f"recording {n['recording_active']}/{n['recording_total']}, "
                f"HDD {', '.join(n['hdd']) or '-'}"
                for n in nvr_attention
            )
            body.append({"type": "TextBlock", "text": lines, "wrap": True, "spacing": "Small"})
        if nvr_nodata:
            label = {"auth_failed": "login failed"}
            lines = "\n".join(
                f"- **{n['name']}** -- {label.get(n['state']) or ('port closed' if n.get('ping') else 'unreachable')}"
                for n in nvr_nodata
            )
            body.append({"type": "TextBlock", "text": f"No data:\n{lines}", "wrap": True, "spacing": "Small"})

    card = {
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
                    "title": "View full snapshot",
                    "url": SNAPSHOT_URL,
                }],
            },
        }],
    }

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(TEAMS_WEBHOOK_URL, json=card)
        print("HTTP", resp.status_code)
        print(resp.text[:500])
        resp.raise_for_status()
        print("Posted full status card to Teams")


if __name__ == "__main__":
    asyncio.run(main())
