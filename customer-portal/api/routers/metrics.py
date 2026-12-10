from fastapi import APIRouter, Depends, Query
from datetime import datetime, timezone
from models import User
from auth import get_current_user
from services.vm import vm
import time

router = APIRouter(prefix="/api/metrics", tags=["metrics"])


def _parse_series(raw: list[dict], metric_name: str) -> list[dict]:
    results = []
    for series in raw:
        host = series.get("metric", {}).get("host", series.get("metric", {}).get("instance", "unknown"))
        data = [{"timestamp": int(v[0]), "value": round(float(v[1]), 2)} for v in series.get("values", [])]
        results.append({"metric": metric_name, "host": host, "data": data})
    return results


def _time_range(period: str):
    now = int(time.time())
    ranges = {
        "1h": (now - 3600, now, "30s"),
        "6h": (now - 21600, now, "2m"),
        "24h": (now - 86400, now, "5m"),
        "7d": (now - 604800, now, "30m"),
        "30d": (now - 2592000, now, "2h"),
    }
    return ranges.get(period, ranges["24h"])


@router.get("/cpu")
async def cpu_metrics(
    period: str = Query("24h"),
    current_user: User = Depends(get_current_user),
):
    hostgroup = current_user.tenant.zabbix_hostgroup if current_user.tenant else ""
    host_filter = ".*"  # All hosts; can be scoped to tenant later
    start, end, step = _time_range(period)
    try:
        raw = await vm.get_cpu_series(host_filter, start, end, step)
        return _parse_series(raw, "cpu_usage_pct")
    except Exception:
        return []


@router.get("/memory")
async def memory_metrics(
    period: str = Query("24h"),
    current_user: User = Depends(get_current_user),
):
    host_filter = ".*"
    start, end, step = _time_range(period)
    try:
        raw = await vm.get_memory_series(host_filter, start, end, step)
        return _parse_series(raw, "memory_usage_pct")
    except Exception:
        return []


@router.get("/disk")
async def disk_metrics(
    period: str = Query("24h"),
    current_user: User = Depends(get_current_user),
):
    host_filter = ".*"
    start, end, step = _time_range(period)
    try:
        raw = await vm.get_disk_series(host_filter, start, end, step)
        return _parse_series(raw, "disk_usage_pct")
    except Exception:
        return []


@router.get("/network")
async def network_metrics(
    period: str = Query("24h"),
    current_user: User = Depends(get_current_user),
):
    host_filter = ".*"
    start, end, step = _time_range(period)
    try:
        raw = await vm.get_network_series(host_filter, start, end, step)
        return _parse_series(raw, "network_rx_bytes")
    except Exception:
        return []
