"""Real host-status history for the dashboard trends.

Zabbix keeps per-host availability only as *current* state, so the portal
records its own snapshot every SNAP_MINUTES per Zabbix host-group scope
(using exactly the same host_status()/categorize_device_type() rules as the
dashboard cards). The dashboard draws its 24 h trends from these rows only:
before enough snapshots exist the chart says so instead of inventing points.
"""
import asyncio, json, os
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import String, Integer, DateTime, Text, select, delete
from sqlalchemy.orm import Mapped, mapped_column

from database import Base, AsyncSessionLocal
from auth import get_current_user
from models import User, Tenant
from services.zabbix import zabbix, categorize_device_type, host_status

SNAP_MINUTES = int(os.environ.get("HOST_TREND_SNAP_MINUTES", "5"))
KEEP_DAYS = int(os.environ.get("HOST_TREND_KEEP_DAYS", "35"))

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


class HostStatusSnapshot(Base):
    __tablename__ = "host_status_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, index=True)
    scope: Mapped[str] = mapped_column(String(200), index=True)  # zabbix hostgroup ("" = all hosts)
    total: Mapped[int] = mapped_column(Integer)
    up: Mapped[int] = mapped_column(Integer)
    down: Mapped[int] = mapped_column(Integer)
    unknown: Mapped[int] = mapped_column(Integer)
    maintenance: Mapped[int] = mapped_column(Integer)
    by_type: Mapped[str] = mapped_column(Text, default="{}")  # {"Servers": {"total":..,"up":..,"down":..,"unknown":..}}


def _count(hosts: list[dict]) -> dict:
    """Same buckets as the dashboard KPI row: maintenance first, then up/down/unknown."""
    c = {"total": 0, "up": 0, "down": 0, "unknown": 0, "maintenance": 0}
    by_type: dict[str, dict] = {}
    for h in hosts:
        st = host_status(h)
        dt = categorize_device_type([g["name"] for g in h.get("hostgroups", [])])
        row = by_type.setdefault(dt, {"total": 0, "up": 0, "down": 0, "unknown": 0})
        row["total"] += 1
        row[st if st in ("up", "down") else "unknown"] += 1
        c["total"] += 1
        if h.get("maintenance_status") == "1":
            c["maintenance"] += 1
        elif st in ("up", "down"):
            c[st] += 1
        else:
            c["unknown"] += 1
    c["by_type"] = by_type
    return c


async def _snapshot_once():
    async with AsyncSessionLocal() as db:
        scopes = {""}  # admins see all hosts
        for (hg,) in (await db.execute(select(Tenant.zabbix_hostgroup).where(Tenant.is_active == True))).all():  # noqa: E712
            if hg and hg.strip():
                scopes.add(hg)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for scope in scopes:
            try:
                hosts = await zabbix.get_hosts(scope)
            except Exception:
                continue  # Zabbix unreachable: record a gap, never a guess
            c = _count(hosts)
            db.add(HostStatusSnapshot(ts=now, scope=scope, total=c["total"], up=c["up"], down=c["down"],
                                      unknown=c["unknown"], maintenance=c["maintenance"],
                                      by_type=json.dumps(c["by_type"])))
        await db.execute(delete(HostStatusSnapshot).where(HostStatusSnapshot.ts < now - timedelta(days=KEEP_DAYS)))
        await db.commit()


async def _loop():
    await asyncio.sleep(20)
    while True:
        try:
            await _snapshot_once()
        except Exception:
            pass
        await asyncio.sleep(SNAP_MINUTES * 60)


_bg: set = set()


def start_trend_recorder():
    t = asyncio.create_task(_loop())
    _bg.add(t)
    return t


@router.get("/trend")
async def host_trend(hours: int = Query(24, ge=1, le=24 * 30), current_user: User = Depends(get_current_user)):
    """Recorded host-status snapshots for the caller's own scope only."""
    t = current_user.tenant
    scope = (t.zabbix_hostgroup or "") if t else ""
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(
            select(HostStatusSnapshot).where(HostStatusSnapshot.scope == scope, HostStatusSnapshot.ts >= since)
            .order_by(HostStatusSnapshot.ts))).scalars().all()
        first = (await db.execute(select(HostStatusSnapshot.ts).where(HostStatusSnapshot.scope == scope)
                                  .order_by(HostStatusSnapshot.ts).limit(1))).scalar_one_or_none()
    return {
        "hours": hours,
        "interval_minutes": SNAP_MINUTES,
        "recording_since": first.isoformat() + "Z" if first else None,
        "points": [{"ts": r.ts.isoformat() + "Z", "total": r.total, "up": r.up, "down": r.down,
                    "unknown": r.unknown, "maintenance": r.maintenance,
                    "by_type": json.loads(r.by_type or "{}")} for r in rows],
    }
