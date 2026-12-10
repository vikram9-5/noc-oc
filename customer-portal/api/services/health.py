import asyncio
import time
import httpx
from config import settings


async def _probe(name: str, url: str, method: str = "GET", up_if=None, **kwargs) -> dict:
    """Hits a service's own health endpoint and times the response.
    Never raises -- a service being down is a normal, expected state to
    report, not an error in this API.

    up_if: optional function(status_code) -> bool. Defaults to "any 2xx/3xx
    response". Some services (GLPI) correctly respond 400/401 to an
    unauthenticated health probe, which still proves the app itself is up
    and reachable, just not "success" in the HTTP-status sense -- so GLPI
    passes a custom predicate below instead of using the default."""
    if up_if is None:
        up_if = lambda code: code < 400

    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.request(method, url, **kwargs)
        elapsed_ms = round((time.monotonic() - start) * 1000)
        return {"name": name, "status": "up" if up_if(resp.status_code) else "down", "response_ms": elapsed_ms}
    except Exception:
        elapsed_ms = round((time.monotonic() - start) * 1000)
        return {"name": name, "status": "down", "response_ms": elapsed_ms}


async def get_application_overview() -> list[dict]:
    """Checks Zabbix, GLPI, Grafana, VictoriaMetrics, and this portal's own
    API -- each against its own official health/ping endpoint, not a guess."""
    zabbix_web_base = settings.ZABBIX_URL.rsplit("/api_jsonrpc.php", 1)[0]
    glpi_base = settings.GLPI_URL.rsplit("/apirest.php", 1)[0]

    results = await _list_gather(
        _probe("Zabbix", f"{zabbix_web_base}/ping"),
        # Any HTTP response (even 400/401 "session token missing") proves
        # GLPI's API is up -- only a connection failure means it's down.
        _probe("GLPI", f"{glpi_base}/apirest.php", up_if=lambda code: code > 0),
        _probe("Grafana", f"{settings.GRAFANA_URL}/api/health"),
        _probe("VictoriaMetrics", f"{settings.VM_URL}/health"),
    )
    # This API answering at all means "Customer Portal" is up by definition.
    results.append({"name": "Customer Portal", "status": "up", "response_ms": 0})
    return results


async def _list_gather(*coros):
    return list(await asyncio.gather(*coros))
