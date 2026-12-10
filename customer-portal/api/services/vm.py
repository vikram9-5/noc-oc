import httpx
from typing import Optional
from config import settings


class VMClient:
    def __init__(self):
        self.url = settings.VM_URL

    async def query_range(self, query: str, start: int, end: int, step: str = "5m") -> list[dict]:
        """Run a PromQL range query against VictoriaMetrics."""
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(
                f"{self.url}/api/v1/query_range",
                params={"query": query, "start": start, "end": end, "step": step},
            )
            if resp.status_code != 200:
                return []
            data = resp.json()
            return data.get("data", {}).get("result", [])

    async def query(self, query: str) -> list[dict]:
        """Run an instant PromQL query."""
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(
                f"{self.url}/api/v1/query",
                params={"query": query},
            )
            if resp.status_code != 200:
                return []
            return resp.json().get("data", {}).get("result", [])

    async def query_scalar(self, query: str) -> Optional[float]:
        """
        Run an instant PromQL query and return a single averaged number, or
        None if the query returned no data (e.g. no matching items yet, or
        the item key doesn't exist on any monitored host). Callers should
        treat None as "show a 'no data' state", never as 0.
        """
        try:
            result = await self.query(query)
        except Exception:
            return None
        if not result:
            return None
        try:
            values = [float(r["value"][1]) for r in result if "value" in r]
        except (KeyError, IndexError, ValueError, TypeError):
            return None
        if not values:
            return None
        return sum(values) / len(values)

    async def get_labels(self) -> list[str]:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{self.url}/api/v1/labels")
            return resp.json().get("data", []) if resp.status_code == 200 else []

    # ── Historical series for the Metrics page ──────────────────────────────
    # NOTE (fixed 2026-08-28): these used to query node_exporter-style metric
    # names (node_cpu_seconds_total, node_memory_MemAvailable_bytes, ...)
    # which NEVER existed in this stack's actual data -- Zabbix data reaches
    # VictoriaMetrics via zabbix-exporter/exporter.py, which republishes every
    # Zabbix item as a metric named "zabbix_<sanitized item key>", labeled
    # host="<technical hostname>" (see that file's sanitize_metric_name()).
    # Rewritten below to match that real naming, using the item keys from
    # Zabbix's official "Linux by Zabbix agent" template (what
    # scripts/register_host_vm.py links). If your monitored hosts use
    # different templates/item keys, override the query via the VM_QUERY_*
    # env vars below instead of editing this file.
    async def get_cpu_series(self, host_filter: str, start: int, end: int, step: str = "5m") -> list[dict]:
        query = settings.VM_QUERY_CPU.replace("$host", host_filter)
        return await self.query_range(query, start, end, step)

    async def get_memory_series(self, host_filter: str, start: int, end: int, step: str = "5m") -> list[dict]:
        query = settings.VM_QUERY_MEMORY.replace("$host", host_filter)
        return await self.query_range(query, start, end, step)

    async def get_disk_series(self, host_filter: str, start: int, end: int, step: str = "5m") -> list[dict]:
        query = settings.VM_QUERY_DISK.replace("$host", host_filter)
        return await self.query_range(query, start, end, step)

    async def get_network_series(self, host_filter: str, start: int, end: int, step: str = "5m") -> list[dict]:
        query = settings.VM_QUERY_NETWORK.replace("$host", host_filter)
        return await self.query_range(query, start, end, step)

    # ── Single current-value gauges for the Dashboard's "Resource
    #    Utilization (Overall)" panel -- averaged across all matching hosts.
    async def get_cpu_gauge(self, host_filter: str = ".*") -> Optional[float]:
        return await self.query_scalar(f"avg({settings.VM_QUERY_CPU_INSTANT.replace('$host', host_filter)})")

    async def get_memory_gauge(self, host_filter: str = ".*") -> Optional[float]:
        return await self.query_scalar(f"avg({settings.VM_QUERY_MEMORY_INSTANT.replace('$host', host_filter)})")

    async def get_disk_gauge(self, host_filter: str = ".*") -> Optional[float]:
        return await self.query_scalar(f"avg({settings.VM_QUERY_DISK_INSTANT.replace('$host', host_filter)})")

    async def get_network_gauge(self, host_filter: str = ".*") -> Optional[float]:
        return await self.query_scalar(f"avg({settings.VM_QUERY_NETWORK_INSTANT.replace('$host', host_filter)})")

    # ── Website/Application monitoring (uptime + SSL cert) ──────────────────
    # For any host in Zabbix's "Website" hostgroup with a Web scenario +
    # "Website certificate by Zabbix agent 2" template (see how
    # sysnetglobal.com was set up). Each website's web.test.* metric NAME
    # embeds its own scenario name, so a single fixed name can't match every
    # site -- these 4 queries are merged by the "host" label instead, which
    # is always the real Zabbix hostname regardless of scenario name.
    async def get_websites(self) -> list[dict]:
        import time

        # Wrapped in max by (host) (last_over_time(...[7d])): the exporter
        # writes each item under its own (possibly stale) lastclock, so a
        # plain instant query misses infrequently-polled items like the
        # Certificate check -- last_over_time(...[7d]) fixes that. Separately,
        # some hosts have two label-set variants of the same metric name
        # (one enriched with a device_type label, one without) which a plain
        # query returns as duplicate series for the same host; max by (host)
        # collapses those to one value per host at the query level.
        fail = await self.query('max by (host) (last_over_time({__name__=~"zabbix_web_test_fail_.*"}[7d]))')
        rspcode = await self.query('max by (host) (last_over_time({__name__=~"zabbix_web_test_rspcode_.*"}[7d]))')
        resptime = await self.query('max by (host) (last_over_time({__name__=~"zabbix_web_test_time_.*_resp"}[7d]))')
        cert_after = await self.query('max by (host) (last_over_time({__name__=~"zabbix_cert_not_after_.*"}[7d]))')

        def _host(series):
            return series.get("metric", {}).get("host")

        def _val(series):
            try:
                return float(series["value"][1])
            except (KeyError, IndexError, ValueError, TypeError):
                return None

        sites: dict[str, dict] = {}
        for s in fail:
            h = _host(s)
            if h:
                sites.setdefault(h, {})["fail"] = _val(s)
        for s in rspcode:
            h = _host(s)
            if h:
                sites.setdefault(h, {})["rspcode"] = _val(s)
        for s in resptime:
            h = _host(s)
            if h:
                v = _val(s)
                sites.setdefault(h, {})["response_ms"] = round(v * 1000) if v is not None else None
        for s in cert_after:
            h = _host(s)
            if h:
                sites.setdefault(h, {})["cert_expires_at"] = _val(s)

        now = time.time()
        results = []
        for host, data in sites.items():
            cert_expires_at = data.get("cert_expires_at")
            # "is not None" -- a plain truthy check would treat a genuine
            # 0.0 (e.g. a host whose cert item never resolved) as "no data"
            # by accident, but would also wrongly treat it as valid data to
            # subtract from `now`, producing a nonsense huge negative
            # days_left instead of the correct "unknown".
            days_left = round((cert_expires_at - now) / 86400, 1) if cert_expires_at is not None and cert_expires_at > 0 else None
            fail_val = data.get("fail")
            results.append({
                "name": host,
                "status": "up" if fail_val == 0 else ("down" if fail_val is not None else "unknown"),
                "response_code": int(data["rspcode"]) if data.get("rspcode") is not None else None,
                "response_ms": data.get("response_ms"),
                "cert_days_left": days_left,
                "cert_status": (
                    "expired" if days_left is not None and days_left < 0
                    else "expiring_soon" if days_left is not None and days_left < 30
                    else "valid" if days_left is not None
                    else "unknown"
                ),
            })
        return sorted(results, key=lambda r: r["name"])

    async def health(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{self.url}/health")
                return resp.status_code == 200
        except Exception:
            return False


vm = VMClient()
