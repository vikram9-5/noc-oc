import re
import asyncio
import time
import httpx
from typing import Optional
from config import settings

_token_cache: dict = {}

# TTL for the get_events() cache below -- a month-range problem-event query
# on this instance's event volume takes 5-7s on the Zabbix/Postgres side
# alone (measured; not fixable by pagination/field tuning, see get_events'
# own comment), and it backs both the dashboard and the incidents page.
# Reporting data doesn't need sub-minute freshness, so cache it instead:
# first load per minute pays the real cost, everything else in that window
# is instant.
EVENTS_CACHE_TTL_SECONDS = 60

# Max staleness for get_events_window() below, in seconds. Deliberately
# smaller than EVENTS_CACHE_TTL_SECONDS and enforced via background
# stale-while-revalidate rather than a blocking TTL -- see that method's
# docstring for why a plain TTL cache still isn't "always fast" for a
# per-second-drifting window like "last N days from right now".
WINDOW_STALE_AFTER_SECONDS = 30


class ZabbixClient:
    def __init__(self):
        self.url = settings.ZABBIX_URL
        self._token: Optional[str] = None
        self._client: Optional[httpx.AsyncClient] = None
        # (hostgroup, time_from, minute-bucket of time_till, max_events) -> (inserted_at, events)
        self._events_cache: dict = {}
        # (hostgroup, window_key, max_events) -> (inserted_at, events), for
        # get_events_window()'s stale-while-revalidate cache.
        self._window_cache: dict = {}
        self._window_refreshing: set = set()

    def _get_client(self) -> httpx.AsyncClient:
        # Reused (not re-opened per call) so repeated requests -- e.g. the
        # dashboard's paginated get_events() loop, which used to open/close
        # a fresh connection for every one of up to 10 sequential pages --
        # get httpx's keep-alive connection pooling instead of paying a new
        # TCP (+TLS) handshake on every single Zabbix API call.
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=30)
        return self._client

    async def _auth(self) -> str:
        if self._token:
            return self._token
        client = self._get_client()
        resp = await client.post(self.url, json={
            "jsonrpc": "2.0", "method": "user.login",
            "params": {"username": settings.ZABBIX_USER, "password": settings.ZABBIX_PASSWORD},
            "id": 1,
        })
        data = resp.json()
        if "error" in data:
            raise Exception(f"Zabbix auth failed: {data['error']}")
        self._token = data["result"]
        return self._token

    async def _call(self, method: str, params: dict) -> dict:
        # Zabbix 6.4+ deprecated, and 7.0+ outright rejects, the classic
        # top-level "auth" JSON-RPC field ("unexpected parameter 'auth'") --
        # the token must go in an Authorization: Bearer header instead.
        token = await self._auth()
        client = self._get_client()
        resp = await client.post(
            self.url,
            json={"jsonrpc": "2.0", "method": method, "params": params, "id": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        data = resp.json()
        if "error" in data:
            # Token might be expired, reset and retry once
            self._token = None
            token = await self._auth()
            resp = await client.post(
                self.url,
                json={"jsonrpc": "2.0", "method": method, "params": params, "id": 1},
                headers={"Authorization": f"Bearer {token}"},
            )
            data = resp.json()
            if "error" in data:
                raise Exception(f"Zabbix API error on {method}: {data['error']}")
        result = data.get("result", [])
        if method == "event.get" and isinstance(result, list):
            await self._attach_r_clock(result)
        return result

    async def _attach_r_clock(self, events: list) -> None:
        """event.get returns r_eventid but NOT r_clock (that field exists only
        in problem.get). Without it every problem looked still-open, so SLA
        downtime ran to "now" and uptime collapsed to ~0%. Look up each
        recovery event's clock and set r_clock ("0" = really still open)."""
        rid_list = list({str(e["r_eventid"]) for e in events
                         if isinstance(e, dict) and "r_eventid" in e and "r_clock" not in e
                         and str(e["r_eventid"]) != "0"})
        clocks: dict[str, str] = {}
        for i in range(0, len(rid_list), 2000):
            rec = await self._call("event.get", {"eventids": rid_list[i:i + 2000],
                                                 "output": ["eventid", "clock"]})
            for r in rec:
                clocks[str(r["eventid"])] = str(r["clock"])
        for e in events:
            if isinstance(e, dict) and "r_eventid" in e and "r_clock" not in e:
                e["r_clock"] = clocks.get(str(e["r_eventid"]), "0")

    async def get_hostgroup_id(self, hostgroup_name: str) -> Optional[str]:
        if not hostgroup_name:
            return None
        result = await self._call("hostgroup.get", {
            "filter": {"name": [hostgroup_name]},
            "output": ["groupid", "name"],
        })
        return result[0]["groupid"] if result else None

    async def get_hosts(self, hostgroup_name: str) -> list[dict]:
        # Zabbix 6.4+ dropped the old host-level available/snmp_available/
        # ipmi_available/jmx_available fields from host.get output entirely
        # (they're silently omitted, not errored on) -- availability now
        # lives per-interface under interfaces[].available. See host_status().
        params = {
            "output": ["hostid", "host", "name", "status", "maintenance_status"],
            "selectInterfaces": ["type", "available", "error", "ip"],
            # Renamed from selectGroups (returns "groups") in Zabbix 6.2+ --
            # the old name is silently ignored (not an error), so this
            # always came back empty and broke categorize_device_type().
            "selectHostGroups": ["name"],
            "filter": {"status": 0},  # enabled hosts only
        }
        if hostgroup_name:
            gid = await self.get_hostgroup_id(hostgroup_name)
            if not gid:
                return []
            params["groupids"] = [gid]
        hosts = await self._call("host.get", params)

        # Fallback for hosts monitored only via Simple checks (e.g. plain
        # ICMP ping, as used on the AP fleet) -- Zabbix never sets
        # interfaces[].available for those, since that field is only
        # touched by the agent/SNMP/IPMI/JMX pollers, not the pinger. Attach
        # each host's icmpping lastvalue so host_status() below has
        # something to fall back on instead of reporting "unknown" forever
        # for a device that's actually up.
        if hosts:
            icmp_items = await self._call("item.get", {
                "output": ["hostid", "lastvalue"],
                "hostids": [h["hostid"] for h in hosts],
                "filter": {"key_": "icmpping"},
            })
            icmp_by_host = {i["hostid"]: i["lastvalue"] for i in icmp_items}
            for h in hosts:
                h["_icmpping"] = icmp_by_host.get(h["hostid"])
        return hosts

    async def get_active_problems(self, hostgroup_name: str) -> list[dict]:
        # problem.get has no selectHosts (its 'objectid' is a triggerid, not
        # a hostid -- unlike event.get, which does support selectHosts and
        # is what get_events() below uses). So host info is looked up
        # separately via trigger.get and attached as a "hosts" key to match
        # the shape callers already expect from event.get-style results.
        params = {
            "output": "extend",
            "selectAcknowledges": "count",
            "selectTags": ["tag", "value"],
            "sortfield": "eventid",
            "sortorder": "DESC",
        }
        if hostgroup_name:
            hosts = await self.get_hosts(hostgroup_name)
            if not hosts:
                return []
            params["hostids"] = [h["hostid"] for h in hosts]
        problems = await self._call("problem.get", params)
        if not problems:
            return []

        trigger_ids = {p["objectid"] for p in problems if p.get("object") == "0"}
        hosts_by_trigger: dict[str, list[dict]] = {}
        if trigger_ids:
            triggers = await self._call("trigger.get", {
                "output": ["triggerid"],
                "triggerids": list(trigger_ids),
                "selectHosts": ["host", "name"],
            })
            hosts_by_trigger = {t["triggerid"]: t.get("hosts", []) for t in triggers}

        for p in problems:
            p["hosts"] = hosts_by_trigger.get(p.get("objectid"), [])
        return problems

    async def get_monitoring_start(self) -> Optional[int]:
        """Clock of the oldest problem event Zabbix still has -- in practice
        when monitoring began (or the housekeeper's cut-off). Before it there
        is no data, so a period there must not read as 100% uptime."""
        cached = getattr(self, "_monitoring_start", None)
        if cached and time.time() - cached[1] < 3600:
            return cached[0]
        events = await self._call("event.get", {
            "output": ["clock"], "source": 0, "object": 0,
            "sortfield": ["clock"], "sortorder": "ASC", "limit": 1,
        })
        start = int(events[0]["clock"]) if events else None
        self._monitoring_start = (start, time.time())
        return start

    async def get_rca_events(self, hostids: list[str], time_from: int, limit: int = 300) -> list[dict]:
        """Problem events on these hosts since time_from that carry an RCA
        message -- "[RCA-Bot] ..." from rca-service (LLM) or "[RCA] ..." from
        the host's zabbix_rca_correlate.py cron. Newest first; each event gets
        an "rca" list of those messages."""
        events = await self._call("event.get", {
            "output": ["eventid", "name", "clock", "severity", "r_eventid"],
            "source": 0, "object": 0, "value": 1,
            "hostids": hostids,
            "time_from": time_from,
            "selectHosts": ["host", "name"],
            "selectAcknowledges": ["clock", "message"],
            "sortfield": ["clock", "eventid"],
            "sortorder": "DESC",
            "limit": limit,
        })
        out = []
        for e in events:
            rca = [a["message"] for a in e.get("acknowledges", [])
                   if a.get("message", "").startswith("[RCA")]
            if rca:
                e["rca"] = rca
                out.append(e)
        return out

    async def get_events(self, hostgroup_name: str, time_from: int, time_till: int, max_events: int = 5000) -> list[dict]:
        # Cache the result per (hostgroup, time_from, time_till-rounded-to-
        # the-minute, max_events) so repeat loads within the TTL are instant.
        # This works well when time_from is stable across calls (e.g.
        # sla.py/reports.py's period_start is a fixed month boundary) -- for
        # a window where BOTH ends drift every second (incidents.py's "last
        # N days from right now"), use get_events_window() below instead,
        # since an exact-match key here would simply never hit.
        cache_key = (hostgroup_name, time_from, time_till // EVENTS_CACHE_TTL_SECONDS, max_events)
        cached = self._events_cache.get(cache_key)
        if cached and (time.time() - cached[0]) < EVENTS_CACHE_TTL_SECONDS:
            return cached[1]

        result = await self._fetch_events_raw(hostgroup_name, time_from, time_till, max_events)

        self._events_cache[cache_key] = (time.time(), result)
        # Opportunistic prune so this doesn't grow unbounded over the
        # process's lifetime -- only runs once the cache has actually
        # accumulated some size, and just drops anything past its TTL.
        if len(self._events_cache) > 50:
            cutoff = time.time() - EVENTS_CACHE_TTL_SECONDS
            self._events_cache = {k: v for k, v in self._events_cache.items() if v[0] >= cutoff}
        return result

    async def get_events_window(self, hostgroup_name: str, window_key: str, time_from: int, time_till: int, max_events: int = 5000) -> list[dict]:
        """Like get_events(), but for a window whose bounds drift every
        second by construction (e.g. incidents.py's "last N days from right
        now": both time_from and time_till are `int(time.time())`-derived on
        every single call). An exact-match TTL cache never hits for that
        shape -- every call looks like a brand new key -- so this keys
        purely on the caller-supplied `window_key` (e.g. "days:1") and never
        blocks past the first-ever call for that key: a stale (but present)
        entry is returned immediately while a background task refreshes it,
        capping real staleness at roughly WINDOW_STALE_AFTER_SECONDS plus one
        query's runtime, without ever making a request wait for that query.
        """
        cache_key = (hostgroup_name, window_key, max_events)
        entry = self._window_cache.get(cache_key)

        if entry is None:
            # Never seen this window before (e.g. just after a restart, or a
            # days= value nobody's requested yet) -- nothing to serve stale,
            # so this one call has to pay the real cost.
            result = await self._fetch_events_raw(hostgroup_name, time_from, time_till, max_events)
            self._window_cache[cache_key] = (time.time(), result)
            return result

        age = time.time() - entry[0]
        if age >= WINDOW_STALE_AFTER_SECONDS and cache_key not in self._window_refreshing:
            self._window_refreshing.add(cache_key)
            asyncio.create_task(self._refresh_events_window(cache_key, hostgroup_name, time_from, time_till, max_events))
        return entry[1]

    async def _refresh_events_window(self, cache_key: tuple, hostgroup_name: str, time_from: int, time_till: int, max_events: int) -> None:
        try:
            result = await self._fetch_events_raw(hostgroup_name, time_from, time_till, max_events)
            self._window_cache[cache_key] = (time.time(), result)
        except Exception:
            # Leave the stale entry in place rather than losing it -- the
            # next request past WINDOW_STALE_AFTER_SECONDS will just retry.
            pass
        finally:
            self._window_refreshing.discard(cache_key)

    async def _fetch_events_raw(self, hostgroup_name: str, time_from: int, time_till: int, max_events: int) -> list[dict]:
        # A flat "limit: 500" here used to mean every caller (the Incidents
        # page's day-range filter, the Dashboard's "SLA this month" figure,
        # the monthly PDF report's downtime/SLA table) silently got back
        # only the newest 500 problem events in [time_from, time_till] --
        # noisy hosts blow through 500 events in under two hours, so a
        # "last 7 days" and "last 365 days" query returned the identical
        # newest-500-events page (same bug: SLA%/downtime figures for a
        # whole month were actually only counting its last ~90 minutes).
        # Paginate backward via eventid_till (event.get has no offset) until
        # the window is exhausted or max_events is hit as a safety cap.
        # page_size 2000 (not 500) cuts round trips for a full 5000-event
        # page from 10 to 3 -- but measured in isolation this barely moved
        # the needle (10.2s -> 9.2s dashboard load): the real cost is on the
        # Zabbix/Postgres side, roughly linear in event count (~1.1ms/event:
        # 500 events ~1.1s, 2000 ~2.6s, 5000 ~5.7s), not per-HTTP-round-trip
        # overhead. selectRelatedObject below was adding to that per-row
        # cost for a field NO caller in this codebase actually reads
        # (grepped -- zero hits on "relatedObject"/"relatedobject" outside
        # this file) -- dropped it since it's pure waste.
        page_size = 2000
        base_params = {
            "time_from": time_from,
            "time_till": time_till,
            "output": "extend",
            "selectHosts": ["host", "name"],
            "selectTags": "extend",  # callers filter to scope=availability (see routers/sla.py, dashboard.py)
            "sortfield": ["clock", "eventid"],
            "sortorder": "DESC",
            "value": 1,  # problem events only
        }
        if hostgroup_name:
            hosts = await self.get_hosts(hostgroup_name)
            if not hosts:
                return []
            base_params["hostids"] = [h["hostid"] for h in hosts]

        all_events: list[dict] = []
        eventid_till: Optional[int] = None
        while len(all_events) < max_events:
            params = {**base_params, "limit": page_size}
            if eventid_till is not None:
                params["eventid_till"] = eventid_till
            batch = await self._call("event.get", params)
            if not batch:
                break
            all_events.extend(batch)
            if len(batch) < page_size:
                break
            eventid_till = min(int(e["eventid"]) for e in batch) - 1

        return all_events[:max_events]

    async def get_events_per_host(self, hostgroup_name: str, time_from: int, time_till: int,
                                   per_host_max: int = 3000, concurrency: int = 8) -> tuple[list[dict], list[str]]:
        """
        Like get_events(), but caps each host's own event count independently
        instead of sorting every host's events together and applying ONE
        shared global cap.

        Why: a global cap sorted newest-first means whichever 2-3 hosts flap
        hardest simply fill the entire cap -- confirmed live on this
        environment: "Windows: Memory utilization is high (Disaster)" alone
        re-fired 4,000+ times for one host in 16 days, and a 20k-event global
        sample was ~87% just the top 10 noisiest hosts. Every quieter host's
        events get silently crowded out of the result, so a host with a
        handful of real incidents mid-period can end up with ZERO fetched
        events and get reported as a perfect 100%-uptime when it wasn't --
        this is what made monthly/yearly report SLA figures look wrong (see
        routers/reports.py, found 2026-09-16). Per-host caps mean only the
        genuinely pathological hosts get truncated (and are named in the
        returned list so callers can say so), while every other host's
        figures are complete.

        Returns (all_events, truncated_hosts) -- truncated_hosts is every
        host whose own event count hit per_host_max (more of ITS events
        exist beyond what was fetched); every host not in that list is complete.
        """
        hosts = await self.get_hosts(hostgroup_name)
        if not hosts:
            return [], []

        sem = asyncio.Semaphore(concurrency)

        async def fetch_one(host: dict) -> tuple[dict, list[dict]]:
            async with sem:
                batch = await self._call("event.get", {
                    "time_from": time_from,
                    "time_till": time_till,
                    "output": "extend",
                    "selectHosts": ["host", "name"],
                    "selectTags": "extend",
                    "sortfield": ["clock", "eventid"],
                    "sortorder": "DESC",
                    "value": 1,
                    "hostids": [host["hostid"]],
                    "limit": per_host_max,
                })
                return host, batch

        results = await asyncio.gather(*(fetch_one(h) for h in hosts))

        all_events: list[dict] = []
        truncated_hosts: list[str] = []
        for host, batch in results:
            all_events.extend(batch)
            if len(batch) >= per_host_max:
                truncated_hosts.append(host.get("name") or host.get("host", "Unknown"))
        return all_events, truncated_hosts

    async def get_triggers(self, hostgroup_name: str) -> list[dict]:
        params = {
            "output": ["triggerid", "description", "priority", "lastchange", "value"],
            "selectHosts": ["host", "name"],
            "filter": {"value": 1},  # only firing
        }
        if hostgroup_name:
            gid = await self.get_hostgroup_id(hostgroup_name)
            if not gid:
                return []
            params["groupids"] = [gid]
        return await self._call("trigger.get", params)

    async def get_wan_links(self) -> list[dict]:
        """ISP/WAN uplink status for the edge firewalls the customer's internet
        connections physically terminate on (see WAN_LINKS_CONFIG). Not
        hostgroup-scoped like get_hosts() -- this is infrastructure-level data
        shown to every viewer of the dashboard, same as get_wan_links()'s
        sibling websites/app_overview sections.

        Reads WAN port name/status/bandwidth by item *name* prefix (e.g.
        "Interface PortA1(") rather than hardcoding the numeric SNMP ifIndex
        those keys embed (net.if.status[ifOperStatus.12]) -- ifIndex isn't
        guaranteed stable across a firewall's SNMP re-discovery, but the
        physical port name is.

        Per port: UP/DOWN, download/upload + last-hour trend, utilization %
        of contracted bandwidth, errors/discards, and "no_traffic" (UP but
        in and out both under {$WAN.NOTRAFFIC.BPS} for the whole last 5
        minutes -- same rule as the Zabbix trigger from
        scripts/setup_isp_monitoring.py, not a single-sample dip).
        """
        host_names = [cfg["host"] for cfg in WAN_LINKS_CONFIG]
        hosts = await self._call("host.get", {
            "output": ["hostid", "host"],
            "filter": {"host": host_names},
        })
        hostid_by_name = {h["host"]: h["hostid"] for h in hosts}
        hostids = list(hostid_by_name.values())
        if not hostids:
            return []

        items, macros = await asyncio.gather(
            self._call("item.get", {
                "hostids": hostids,
                "output": ["itemid", "hostid", "name", "key_", "lastvalue", "value_type"],
            }),
            self._call("usermacro.get", {"hostids": hostids, "output": ["hostid", "macro", "value"]}),
        )
        items_by_host: dict[str, list[dict]] = {}
        for it in items:
            items_by_host.setdefault(it["hostid"], []).append(it)
        macros_by_host: dict[str, dict[str, str]] = {}
        for m in macros:
            macros_by_host.setdefault(m["hostid"], {})[m["macro"]] = m["value"]

        def _num(item: Optional[dict]) -> Optional[float]:
            if not item or item.get("lastvalue") in (None, ""):
                return None
            try:
                return float(item["lastvalue"])
            except (TypeError, ValueError):
                return None

        def _macro(hostid: str, name: str, default: float) -> float:
            try:
                return float(macros_by_host.get(hostid, {}).get(name, default))
            except (TypeError, ValueError):
                return default

        def _port_item(host_items: list[dict], port: str, fragment: str) -> Optional[dict]:
            prefix = f"Interface {port}("
            return next((it for it in host_items if it["name"].startswith(prefix) and fragment in it["name"]), None)

        # Last hour of in/out samples for every WAN port in one history.get
        # per value type -- feeds both the sparkline and the 5-minute
        # sustained no-traffic check.
        traffic_items = [
            it
            for cfg in WAN_LINKS_CONFIG if hostid_by_name.get(cfg["host"])
            for port, _ in cfg["wan_ports"]
            for frag in ("Bits received", "Bits sent")
            if (it := _port_item(items_by_host.get(hostid_by_name[cfg["host"]], []), port, frag))
        ]
        now = int(time.time())
        samples: dict[str, list[tuple[int, float]]] = {}
        by_vtype: dict[str, list[str]] = {}
        for it in traffic_items:
            by_vtype.setdefault(it["value_type"], []).append(it["itemid"])
        for vtype, itemids in by_vtype.items():
            rows = await self._call("history.get", {
                "history": int(vtype), "itemids": itemids, "time_from": now - WAN_TREND_SECONDS,
                "output": ["itemid", "clock", "value"], "sortfield": "clock", "sortorder": "ASC",
            })
            for r in rows:
                samples.setdefault(r["itemid"], []).append((int(r["clock"]), float(r["value"])))

        def _sustained_below(item: Optional[dict], threshold: float) -> bool:
            window = [v for c, v in samples.get(item["itemid"], []) if c >= now - NO_TRAFFIC_WINDOW_SECONDS] if item else []
            return bool(window) and max(window) < threshold

        def _trend_mbps(item: Optional[dict]) -> list[float]:
            return [round(v / 1_000_000, 2) for _, v in samples.get(item["itemid"], [])] if item else []

        links: list[dict] = []
        for cfg in WAN_LINKS_CONFIG:
            hostid = hostid_by_name.get(cfg["host"])
            if not hostid:
                # Not (or no longer) a Zabbix host -- config drift, not a link
                # state; a permanent "Unknown" row would just be noise.
                continue
            host_items = items_by_host.get(hostid, [])

            ping = next((it for it in host_items if it["key_"] == "icmpping"), None)
            rtt = _num(next((it for it in host_items if it["key_"] == "icmppingsec"), None))
            loss = _num(next((it for it in host_items if it["key_"] == "icmppingloss"), None))
            packet_loss_pct = round(loss, 2) if loss is not None else None
            # icmppingsec reads 0 when every probe was lost -- that's "no
            # reply", not a 0 ms round trip.
            latency_ms = round(rtt * 1000, 1) if rtt is not None and packet_loss_pct != 100 else None

            if ping is None or ping.get("lastvalue") in (None, ""):
                device_status = "unknown"
            else:
                device_status = "up" if ping["lastvalue"] == "1" else "down"

            if not cfg["wan_ports"]:
                links.append({
                    "site": cfg["site"], "link_name": cfg["device"],
                    "status": device_status, "latency_ms": latency_ms, "packet_loss_pct": packet_loss_pct,
                    "bandwidth_in_mbps": None, "bandwidth_out_mbps": None,
                })
                continue

            no_traffic_bps = _macro(hostid, "{$WAN.NOTRAFFIC.BPS}", NO_TRAFFIC_THRESHOLD_BPS)
            util_warn_pct = _macro(hostid, "{$WAN.UTIL.WARN}", WAN_UTIL_WARN_PCT)

            for port, label in cfg["wan_ports"]:
                status_item = _port_item(host_items, port, "Operational status")
                in_item = _port_item(host_items, port, "Bits received")
                out_item = _port_item(host_items, port, "Bits sent")
                bw_in, bw_out = _num(in_item), _num(out_item)

                if status_item is None or status_item.get("lastvalue") in (None, ""):
                    link_status = "unknown"
                elif status_item["lastvalue"] != "1":
                    link_status = "down"
                elif _sustained_below(in_item, no_traffic_bps) and _sustained_below(out_item, no_traffic_bps):
                    # Interface is operationally "up" (carrier/link light on --
                    # the ISP circuit is physically present) but passing
                    # essentially zero data. Distinct from "down": this is the
                    # "ISP says the line is fine but nothing's routing"
                    # failure mode (bad routing/NAT, ISP-side outage upstream
                    # of the last-mile, port shut at their end) -- worth its
                    # own alarm since it wouldn't otherwise trip a link-down check.
                    link_status = "no_traffic"
                else:
                    link_status = "up"

                # Utilization is only meaningful against the contracted ISP
                # bandwidth; fall back to the port's negotiated speed (and
                # say so) when the NOC hasn't filled that macro in yet.
                capacity_mbps = _macro(hostid, f'{{$WAN.CAPACITY.MBPS:"{port}"}}', 0) or None
                capacity_source = "contract" if capacity_mbps else None
                speed = _num(_port_item(host_items, port, "Speed"))
                if not capacity_mbps and speed and speed < IFSPEED_UNKNOWN:
                    capacity_mbps, capacity_source = speed / 1_000_000, "port"
                utilization_pct = None
                if capacity_mbps and (bw_in is not None or bw_out is not None):
                    utilization_pct = round(max(bw_in or 0, bw_out or 0) / (capacity_mbps * 1_000_000) * 100, 1)

                links.append({
                    "site": cfg["site"], "link_name": f"{cfg['device']} - {label} ({port})",
                    "status": link_status, "latency_ms": latency_ms, "packet_loss_pct": packet_loss_pct,
                    "bandwidth_in_mbps": round(bw_in / 1_000_000, 2) if bw_in is not None else None,
                    "bandwidth_out_mbps": round(bw_out / 1_000_000, 2) if bw_out is not None else None,
                    "capacity_mbps": round(capacity_mbps, 1) if capacity_mbps else None,
                    "capacity_source": capacity_source,
                    "utilization_pct": utilization_pct,
                    "high_utilization": utilization_pct is not None and utilization_pct >= util_warn_pct,
                    "errors_in": _num(_port_item(host_items, port, "Inbound packets with errors")),
                    "errors_out": _num(_port_item(host_items, port, "Outbound packets with errors")),
                    "discards_in": _num(_port_item(host_items, port, "Inbound packets discarded")),
                    "discards_out": _num(_port_item(host_items, port, "Outbound packets discarded")),
                    "trend_in_mbps": _trend_mbps(in_item),
                    "trend_out_mbps": _trend_mbps(out_item),
                })
        return links

    async def get_internet_checks(self) -> list[dict]:
        """Public ICMP targets pinged from the Zabbix server (host
        INTERNET_REACH_HOST, created by scripts/setup_isp_monitoring.py) --
        "is the internet reachable at all", independent of any one WAN port."""
        hosts = await self._call("host.get", {"output": ["hostid"], "filter": {"host": [INTERNET_REACH_HOST]}})
        if not hosts:
            return []
        items = await self._call("item.get", {
            "hostids": hosts[0]["hostid"], "output": ["key_", "lastvalue"], "search": {"key_": "icmpping"},
        })
        checks: dict[str, dict] = {}
        for it in items:
            kind, _, rest = it["key_"].partition("[")
            target = rest.split(",")[0].rstrip("]")
            row = checks.setdefault(target, {"target": target, "status": "unknown", "latency_ms": None, "packet_loss_pct": None})
            if it.get("lastvalue") in (None, ""):
                continue
            value = float(it["lastvalue"])
            if kind == "icmpping":
                row["status"] = "up" if value == 1 else "down"
            elif kind == "icmppingsec":
                row["latency_ms"] = round(value * 1000, 1)
            elif kind == "icmppingloss":
                row["packet_loss_pct"] = round(value, 1)
        return list(checks.values())

    async def get_host_availability(self, hostgroup_name: str, time_from: int, time_till: int) -> list[dict]:
        """Get availability data for SLA calculation."""
        hosts = await self.get_hosts(hostgroup_name)
        if not hosts:
            return []
        host_ids = [h["hostid"] for h in hosts]
        # Use event.get to find all problems and calculate uptime
        problems = await self._call("event.get", {
            "hostids": host_ids,
            "time_from": time_from,
            "time_till": time_till,
            "output": "extend",
            "selectHosts": ["host", "name"],
            "selectRelatedObject": ["description"],
            "value": 1,
            "limit": 1000,
        })
        return hosts, problems


# Edge firewalls the customer's ISP circuits physically terminate on, and
# which of their SNMP-discovered ports are the WAN uplinks (vs LAN/VLAN/
# tunnel interfaces also present on the device). Port names are the Sophos
# interface labels as they appear in Zabbix item names, confirmed against
# live SNMP data on 2026-09-09:
#   - Firewall 1 (172.16.21.1): dual-ISP, WAN on PortA1/PortA2.
#   - Firewall 2 (172.16.16.1): single ISP, WAN on Port1 (confirmed with
#     the customer at panel build time -- Port1 isn't self-evident from
#     the port name alone like "PortA*" is).
#   - Firewall 4 (10.11.12.1): SNMP view on this device exposes only
#     host-level OIDs (12 items total, no ifTable) -- no per-port data
#     available, so it's ICMP-reachability-only here.
WAN_LINKS_CONFIG = [
    {"host": "Sysnet HO Sophos Firewall 1", "site": "HO", "device": "Firewall 1",
     "wan_ports": [("PortA1", "ISP Link 1"), ("PortA2", "ISP Link 2")]},
    {"host": "Sysnet HO Sophos Firewall 2", "site": "HO", "device": "Firewall 2",
     "wan_ports": [("Port1", "ISP Link 1")]},
    {"host": "Bangaluru Firewall 4", "site": "HO", "device": "Firewall 4",
     "wan_ports": []},
]

# Fallbacks for the per-firewall host macros scripts/setup_isp_monitoring.py
# creates (and the NOC edits in the Zabbix UI) -- the same macros drive the
# Zabbix "No traffic" / "High utilization" triggers, so the dashboard and the
# alerts always agree:
#   {$WAN.NOTRAFFIC.BPS}           in AND out both below this for 5m = "no_traffic"
#   {$WAN.UTIL.WARN}               utilization % that flags a link
#   {$WAN.CAPACITY.MBPS:"<port>"}  contracted ISP bandwidth, 0 = unknown
NO_TRAFFIC_THRESHOLD_BPS = 1000
WAN_UTIL_WARN_PCT = 80
NO_TRAFFIC_WINDOW_SECONDS = 300
WAN_TREND_SECONDS = 3600
# SNMP ifSpeed is a 32-bit gauge; this value means "faster than 4.29 Gbps /
# not reported" (PortA1/A2 on Firewall 1), so it can't be used as capacity.
IFSPEED_UNKNOWN = 4294967295

INTERNET_REACH_HOST = "ISP Internet Reachability"

# Device-type keyword patterns, checked against host group names in order --
# first match wins. Matches the categories a NOC typically cares about
# separately (each has different failure blast-radius). Hosts in groups
# that don't match anything fall into "Other Devices".
DEVICE_TYPE_PATTERNS = [
    ("Switches", ("switch",)),
    ("Firewalls", ("firewall", "fw")),
    ("Routers", ("router",)),
    ("Load Balancers", ("load balancer", "loadbalancer", "lb")),
    ("Storage", ("storage", "san", "nas")),
    ("Websites", ("website",)),
    ("AP", ("ap",)),
    ("CCTV / NVR", ("nvr", "cctv")),
    ("Servers", ("server",)),
]


def categorize_device_type(group_names: list[str]) -> str:
    lowered = [g.lower() for g in group_names]
    for label, keywords in DEVICE_TYPE_PATTERNS:
        for g in lowered:
            if any(kw in g for kw in keywords):
                return label
    return "Other Devices"


def host_status(host: dict) -> str:
    """
    Returns "up" / "down" / "unknown" for a host, checking ALL of its
    interfaces (agent/SNMP/IPMI/JMX) via host["interfaces"][].available --
    not a host-level available field, which Zabbix 6.4+ no longer returns
    from host.get at all (host.get() above requests selectInterfaces for
    exactly this reason). A host counts as "down" if ANY interface reports
    unavailable (2); "up" if any reports available (1); otherwise unknown.

    Interface availability is never set for a host monitored only by Simple
    checks (plain ICMP ping, no agent/SNMP/IPMI/JMX item) -- e.g. the AP
    fleet -- since that field is only touched by those four pollers, not
    the pinger. For such hosts (interfaces all "unknown"), fall back to the
    host's icmpping item lastvalue, attached by get_hosts() as "_icmpping".
    """
    values = [iface.get("available", "0") for iface in host.get("interfaces", [])]
    if "2" in values:
        return "down"
    if "1" in values:
        return "up"
    icmp = host.get("_icmpping")
    if icmp == "1":
        return "up"
    if icmp == "0":
        return "down"
    return "unknown"


# Triggers tagged scope=availability that are NOT the device being down: one
# switch port losing link, or a disk filling up. Counting them made a switch
# with a few unused ports "down" all month (CET-SF-DIST2 showed 7% uptime).
_NOT_HOST_DOWN = re.compile(r"Interface .*Link down|Space is low|Space is critically low|disk space", re.I)


def is_host_down_event(e: dict) -> bool:
    """True if this problem event means the device itself is unavailable."""
    if not any(t.get("tag") == "scope" and t.get("value") == "availability" for t in e.get("tags", [])):
        return False
    return not _NOT_HOST_DOWN.search(e.get("name", ""))


def compute_host_downtime(events: list[dict], period_end: int) -> tuple[dict[str, int], dict[str, int]]:
    """Per-host downtime (whole minutes) and incident counts from a list of
    problem events (event.get value=1 output; each carries clock/r_clock/hosts).

    Downtime is the UNION of each host's problem time-intervals, not a naive
    sum of (end - start) per event. A host with several concurrently-firing
    triggers -- or one flapping trigger re-firing thousands of times (see
    incidents.py's docstring: one noisy host can hit get_events()'s 5000-event
    cap in under a day) -- would otherwise have the same wall-clock downtime
    window counted once per overlapping event, inflating a host's reported
    downtime past the length of the period itself (observed: a host showing
    836,035 downtime-minutes in a 9-day, 12,960-minute report period).
    """
    host_intervals: dict[str, list[tuple[int, int]]] = {}
    host_incidents: dict[str, int] = {}
    for e in events:
        hosts = e.get("hosts", [])
        h_name = hosts[0].get("name", "Unknown") if hosts else "Unknown"
        r_clock = e.get("r_clock")
        end_ts = int(r_clock) if (r_clock and r_clock != "0") else period_end
        start_ts = int(e["clock"])
        host_incidents[h_name] = host_incidents.get(h_name, 0) + 1
        if end_ts <= start_ts:
            continue
        host_intervals.setdefault(h_name, []).append((start_ts, end_ts))

    host_downtime: dict[str, int] = {}
    for h_name, intervals in host_intervals.items():
        intervals.sort()
        merged = [intervals[0]]
        for start, end in intervals[1:]:
            last_start, last_end = merged[-1]
            if start <= last_end:  # overlaps (or touches) the current run -- extend it
                merged[-1] = (last_start, max(last_end, end))
            else:
                merged.append((start, end))
        host_downtime[h_name] = sum(end - start for start, end in merged) // 60

    return host_downtime, host_incidents


zabbix = ZabbixClient()


# ── RCA correlation ──────────────────────────────────────────────────────────
# Mirrors /root/zabbix_rca_correlate.py's matching rule exactly (same category
# tag set, same scope=availability requirement, same time window) so the
# portal's RCA view and the messages that script writes into Zabbix agree on
# what caused what. See that script's docstring for why scope=availability is
# required on both sides -- without it, a switch merely running in
# half-duplex (scope=performance) got wrongly linked to an unrelated
# disk-space alert on a real production host during testing.
RCA_CAUSE_CATEGORIES = {"Firewall", "Switch"}
RCA_SYMPTOM_CATEGORIES = {"Server", "Storage", "NVR", "AP", "Website"}
RCA_WINDOW_SECONDS = 1800  # 30 min


def _tag_value(problem: dict, tag: str) -> Optional[str]:
    return next((t["value"] for t in problem.get("tags", []) if t["tag"] == tag), None)


def build_rca_groups(problems: list[dict]) -> list[dict]:
    """
    Group currently-active problems into cause -> [symptoms] clusters.
    `problems` is the output of get_active_problems() (already carries tags
    and a "hosts" list per problem). Returns a list of
    {cause: <problem+host>, symptoms: [<problem+host>, ...]}, most recent
    cause first. Problems that don't match any rule (no category/scope tag,
    or a symptom with no cause in its time window) are simply omitted --
    this is a "here's what we could correlate" view, not a full incident list
    (get_active_problems already covers that).
    """
    def host_fields(p: dict) -> dict:
        hosts = p.get("hosts", [])
        h = hosts[0] if hosts else {}
        # "host" = display name (shown in the UI); "host_key" = Zabbix
        # technical hostname, which is what VictoriaMetrics's host= label
        # actually matches (the two differ for some hosts, e.g. CCTV/branch
        # devices) -- needed to pull the evidence graph for the right series.
        return {"host": h.get("name", "Unknown"), "host_key": h.get("host", "")}

    available = [p for p in problems if _tag_value(p, "scope") == "availability"]
    causes = [p for p in available if _tag_value(p, "category") in RCA_CAUSE_CATEGORIES]
    symptoms = [p for p in available if _tag_value(p, "category") in RCA_SYMPTOM_CATEGORIES]

    groups: dict[str, dict] = {}
    for s in symptoms:
        s_clock = int(s["clock"])
        candidates = [c for c in causes
                      if int(c["clock"]) <= s_clock <= int(c["clock"]) + RCA_WINDOW_SECONDS]
        if not candidates:
            continue
        best = max(candidates, key=lambda c: int(c["clock"]))
        group = groups.setdefault(best["eventid"], {
            "cause": {**best, **host_fields(best)},
            "symptoms": [],
        })
        group["symptoms"].append({**s, **host_fields(s)})

    return sorted(groups.values(), key=lambda g: int(g["cause"]["clock"]), reverse=True)


def _nvr_cameras(d: dict, fresh) -> list[dict]:
    """Per-channel online/recording for one NVR, named from the LLD item name
    "Camera [<CHNAME>]: Online". online/recording are None when that item has
    no fresh value (unsupported / never polled)."""
    cams: dict[str, dict] = {}
    for k, i in d.items():
        for prefix, field in (("nvr.channel.online[", "online"), ("nvr.channel.record[", "recording")):
            if not k.startswith(prefix):
                continue
            no = k[len(prefix):-1]
            cam = cams.setdefault(no, {"channel": no, "name": None, "online": None, "recording": None})
            name = i.get("name", "")
            if cam["name"] is None and name.startswith("Camera [") and "]:" in name:
                cam["name"] = name[len("Camera ["):name.rindex("]:")]
            if fresh(i):
                cam[field] = i["lastvalue"] == "1"
    for c in cams.values():
        c["name"] = c["name"] or f"Channel {c['channel']}"
    return sorted(cams.values(), key=lambda c: int(c["channel"]) if c["channel"].isdigit() else 0)


async def get_nvr_status(hostgroup_name: str = "", nvr_group: str = "NVR") -> list[dict]:
    """Per-NVR CCTV summary (uptime / channels online / recording / HDD) from
    the "Hikvision NVR by ISAPI" template items on hosts in the NVR group.
    If the tenant has a hostgroup, only NVRs that are also in it are shown."""
    gid = await zabbix.get_hostgroup_id(nvr_group)
    if not gid:
        return []
    hosts = await zabbix._call("host.get", {
        "output": ["hostid", "name"], "groupids": [gid], "filter": {"status": 0},
    })
    if hostgroup_name:
        allowed = {h["hostid"] for h in await zabbix.get_hosts(hostgroup_name)}
        hosts = [h for h in hosts if h["hostid"] in allowed]
    if not hosts:
        return []
    items = await zabbix._call("item.get", {
        "output": ["hostid", "name", "key_", "lastvalue", "lastclock", "state", "error"],
        "hostids": [h["hostid"] for h in hosts],
        "filter": {"status": 0},
    })
    by_host: dict[str, dict] = {}
    for i in items:
        if "{#" not in i["key_"]:
            by_host.setdefault(i["hostid"], {})[i["key_"]] = i

    def fresh(i):
        return i and i.get("lastclock", "0") != "0" and i.get("state") == "0"

    rows = []
    for h in hosts:
        d = by_host.get(h["hostid"], {})
        status_item = d.get("nvr.isapi.status")
        online = [i for k, i in d.items() if k.startswith("nvr.channel.online[") and fresh(i)]
        record = [i for k, i in d.items() if k.startswith("nvr.channel.record[") and fresh(i)]
        hdds = [i["lastvalue"] for k, i in d.items() if k.startswith("nvr.hdd.status[") and fresh(i)]
        up = d.get("nvr.uptime")
        ping = d.get("icmpping")
        if fresh(status_item) or online:
            state, error = "ok", None
        else:
            err = (status_item or {}).get("error", "") or ""
            state = "auth_failed" if ("401" in err or "403" in err) else "unreachable"
            error = err[:120] or None
        rows.append({
            "name": h["name"],
            "state": state,
            "error": error,
            "ping": (ping or {}).get("lastvalue") == "1" if ping else None,
            "uptime_seconds": int(float(up["lastvalue"])) if fresh(up) and up["lastvalue"] else None,
            "channels_total": len(online),
            "channels_online": sum(1 for i in online if i["lastvalue"] == "1"),
            "recording_total": len(record),
            "recording_active": sum(1 for i in record if i["lastvalue"] == "1"),
            "hdd": hdds,
            "cameras": _nvr_cameras(d, fresh),
        })
    order = {"ok": 0, "auth_failed": 1, "unreachable": 2}
    rows.sort(key=lambda r: (order[r["state"]], r["name"].lower()))
    return rows


async def clamp_to_monitoring(period_start: int, period_end: int) -> tuple[int, Optional[str], bool]:
    """(start, note, no_data) for an SLA period, given when monitoring began.
    A period entirely before it has no data at all; one that straddles it is
    measured from that point only -- otherwise the unmonitored days count as
    downtime-free and inflate uptime."""
    from datetime import datetime
    try:
        first = await zabbix.get_monitoring_start()
    except Exception:
        return period_start, None, False
    if not first or first <= period_start:
        return period_start, None, False
    since = datetime.fromtimestamp(first).strftime("%d %b %Y")
    if first > period_end:
        return period_start, f"No monitoring data for this period -- monitoring started on {since}.", True
    return first, f"Monitoring started on {since}; uptime is measured from then, not the start of the period.", False
