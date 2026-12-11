"""Remote Desktop page (admin only): Windows servers from Zabbix, with a Guacamole (browser)
link and a downloadable .rdp file for mstsc. The .rdp file holds only the address -- never a password."""
import base64
import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from auth import get_admin_user
from models import User
from services.zabbix import zabbix, host_status

router = APIRouter(prefix="/api/rdp", tags=["rdp"])

# Guacamole connection ids (guac-db guacamole_connection), created 2026-12-10
GUAC_CONNECTIONS = {"Tally": 1, "SGT-DBSRV01": 2, "Servicedesk": 3, "UAT-BOT_MIS": 4, "llama": 5,
                    "server172.16.15.15": 6}
GUAC_BASE = "/guacamole/#/client/"


def _guac_link(name: str) -> str | None:
    cid = GUAC_CONNECTIONS.get(name)
    if cid is None:
        return None
    return GUAC_BASE + base64.b64encode(f"{cid}".encode() + b"\0c\0postgresql").decode()


async def _windows_hosts() -> list[dict]:
    tpls = await zabbix._call("template.get", {"output": ["templateid"], "search": {"host": "Windows"}})
    if not tpls:
        return []
    hosts = await zabbix._call("host.get", {
        "output": ["hostid", "host", "name", "status", "maintenance_status"],
        "templateids": [t["templateid"] for t in tpls], "filter": {"status": 0},
        "selectInterfaces": ["ip", "type", "main", "available", "error"]})
    out = []
    for h in hosts:
        ip = next((i["ip"] for i in h.get("interfaces", []) if i.get("main") == "1" and i.get("ip")), "")
        if ip:
            out.append({"hostid": h["hostid"], "name": h["name"], "ip": ip, "status": host_status(h),
                        "guacamole": _guac_link(h["name"])})
    return sorted(out, key=lambda x: x["name"].lower())


@router.get("/servers")
async def list_servers(current_user: User = Depends(get_admin_user)):
    raise HTTPException(410, "Server RDP list removed. Use Sysnet Central.")
    try:
        return await _windows_hosts()
    except Exception:
        raise HTTPException(502, "Could not read the server list from monitoring")


@router.get("/file/{hostid}")
async def rdp_file(hostid: str, current_user: User = Depends(get_admin_user)):
    raise HTTPException(410, "The .rdp (mstsc) download is disabled. Use Sysnet Central.")
    if not hostid.isdigit():
        raise HTTPException(400, "bad host id")
    h = next((x for x in await _windows_hosts() if x["hostid"] == hostid), None)
    if not h:
        raise HTTPException(404, "Not a monitored Windows server")
    body = "\r\n".join([
        f"full address:s:{h['ip']}:3389",
        "prompt for credentials:i:1",
        "authentication level:i:2",
        "screen mode id:i:2",
        "use multimon:i:0",
        "redirectclipboard:i:1",
        "redirectdrives:i:0",
        "redirectprinters:i:0",
        "autoreconnection enabled:i:1",
        "",
    ])
    fname = re.sub(r"[^A-Za-z0-9._-]+", "_", h["name"]) + ".rdp"
    return Response(body, media_type="application/x-rdp",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})
