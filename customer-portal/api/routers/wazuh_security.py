"""
Wazuh security overview for the portal (admin only, read-only).

  GET /api/wazuh/security/overview?range=24h|7d|30d
      severity totals, trend, top rules / source IPs / reporting sources,
      MITRE tactics, alert groups, and the latest high-severity alerts.

Data comes from the Wazuh indexer (wazuh-alerts-*) using the read-only
portal_ro user; nothing is written to Wazuh.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth import get_admin_user
from database import get_db
from models import User, WazuhNetDevice
from routers.wazuh import indexer_search

router = APIRouter(prefix="/api/wazuh/security", tags=["wazuh"])

RANGES = {"24h": ("now-24h", "1h"), "7d": ("now-7d", "6h"), "30d": ("now-30d", "1d")}
# Wazuh rule levels -> portal severity bands
BANDS = [("critical", 12, 16), ("high", 8, 11), ("medium", 4, 7), ("low", 0, 3)]


def _buckets(res: dict, name: str) -> list:
    return ((res.get("aggregations") or {}).get(name) or {}).get("buckets") or []


SEV_RANGE = {"critical": (12, 16), "high": (8, 11), "medium": (4, 7), "low": (0, 3), "all": (3, 16)}
ALERT_ID_RE = __import__("re").compile(r"^[A-Za-z0-9_-]{1,64}$")
INDEX_RE = __import__("re").compile(r"^wazuh-alerts-[0-9a-z.\-]{1,40}$")


async def _names(db: AsyncSession) -> dict:
    return {d.ip: d.name for d in (await db.execute(select(WazuhNetDevice))).scalars().all()}


def _source(s: dict, names: dict) -> str:
    ag = s.get("agent") or {}
    return ag.get("name") if ag.get("id") != "000" else names.get(s.get("location"), s.get("location"))


@router.get("/alerts")
async def list_alerts(range: str = Query("24h"), severity: str = Query("all"), q: str = Query("", max_length=100),
                      rule_id: str = Query("", max_length=10), srcip: str = Query("", max_length=45),
                      page: int = Query(1, ge=1, le=200), size: int = Query(25, ge=5, le=100),
                      _: User = Depends(get_admin_user), db: AsyncSession = Depends(get_db)):
    """Alerts for one severity band (the clickable cards on the overview)."""
    if range not in RANGES or severity not in SEV_RANGE:
        raise HTTPException(400, "bad range or severity")
    lo, hi = SEV_RANGE[severity]
    flt = [{"range": {"timestamp": {"gte": RANGES[range][0]}}},
           {"range": {"rule.level": {"gte": max(lo, 3), "lte": hi}}}]
    if rule_id:
        flt.append({"term": {"rule.id": rule_id}})
    if srcip:
        flt.append({"term": {"data.srcip": srcip}})
    must = []
    term = q.strip()
    if term:
        # full-text for words, plus partial match on keyword fields (e.g. "195.133" or "Firewall")
        wild = "*" + "".join(c for c in term if c.isalnum() or c in ".:-_ ") + "*"
        # a portal device name ("HO-Firewall-1") -> its IP, since syslog alerts carry only the IP
        dev_ips = [ip for ip, n in (await _names(db)).items() if term.lower() in n.lower()]
        must.append({"bool": {"minimum_should_match": 1, "should": [
            {"simple_query_string": {"query": term, "default_operator": "and", "fields": ["full_log"]}},
            *[{"wildcard": {f: {"value": wild, "case_insensitive": True}}}
              for f in ("rule.description", "data.srcip", "data.dstip", "location", "agent.name",
                        "data.dstuser", "rule.id")],
            *([{"terms": {"location": dev_ips}}] if dev_ips else []),
        ]}})
    res = await indexer_search("wazuh-alerts-*", {
        "from": (page - 1) * size, "size": size, "track_total_hits": True,
        "sort": [{"timestamp": "desc"}],
        "query": {"bool": {"filter": flt, "must": must}},
        "_source": ["timestamp", "rule.id", "rule.level", "rule.description", "rule.mitre.tactic",
                    "agent.id", "agent.name", "location", "data.srcip", "data.dstuser", "data.dstport"],
    })
    if not res:
        raise HTTPException(502, "Wazuh indexer is not reachable")
    names = await _names(db)
    hits = (res.get("hits") or {}).get("hits") or []
    return {
        "total": ((res.get("hits") or {}).get("total") or {}).get("value", 0),
        "page": page, "size": size,
        "items": [{
            "id": h["_id"], "index": h["_index"], "timestamp": s.get("timestamp"),
            "level": (s.get("rule") or {}).get("level"), "rule_id": (s.get("rule") or {}).get("id"),
            "description": (s.get("rule") or {}).get("description"),
            "tactics": ((s.get("rule") or {}).get("mitre") or {}).get("tactic") or [],
            "source": _source(s, names), "srcip": (s.get("data") or {}).get("srcip"),
            "user": (s.get("data") or {}).get("dstuser"), "dstport": (s.get("data") or {}).get("dstport"),
        } for h in hits for s in [h["_source"]]],
    }


@router.get("/alerts/{index}/{alert_id}")
async def alert_detail(index: str, alert_id: str, _: User = Depends(get_admin_user),
                       db: AsyncSession = Depends(get_db)):
    """Full alert document for the View panel."""
    if not INDEX_RE.match(index) or not ALERT_ID_RE.match(alert_id):
        raise HTTPException(400, "bad alert reference")
    res = await indexer_search(index, {"size": 1, "query": {"ids": {"values": [alert_id]}}})
    hits = ((res or {}).get("hits") or {}).get("hits") or []
    if not hits:
        raise HTTPException(404, "Alert not found (it may be older than the 30-day retention)")
    s = hits[0]["_source"]
    r = s.get("rule") or {}
    return {
        "id": alert_id, "index": index, "timestamp": s.get("timestamp"),
        "source": _source(s, await _names(db)),
        "rule": {"id": r.get("id"), "level": r.get("level"), "description": r.get("description"),
                 "groups": r.get("groups") or [], "firedtimes": r.get("firedtimes"),
                 "mitre": r.get("mitre") or {}, "pci_dss": r.get("pci_dss") or [], "gdpr": r.get("gdpr") or [],
                 "nist_800_53": r.get("nist_800_53") or [], "hipaa": r.get("hipaa") or []},
        "agent": s.get("agent") or {}, "location": s.get("location"),
        "decoder": (s.get("decoder") or {}).get("name"),
        "data": s.get("data") or {}, "full_log": s.get("full_log") or "",
        "syscheck": s.get("syscheck"),
    }


@router.get("/overview")
async def overview(range: str = Query("24h"), _: User = Depends(get_admin_user),
                   db: AsyncSession = Depends(get_db)):
    if range not in RANGES:
        raise HTTPException(400, "range must be 24h, 7d or 30d")
    since, interval = RANGES[range]
    flt = [{"range": {"timestamp": {"gte": since}}}, {"range": {"rule.level": {"gte": 3}}}]
    res = await indexer_search("wazuh-alerts-*", {
        "size": 0,
        "track_total_hits": True,
        "query": {"bool": {"filter": flt}},
        "aggs": {
            "sev": {"range": {"field": "rule.level",
                              "ranges": [{"key": k, "from": lo, "to": hi + 1} for k, lo, hi in BANDS]}},
            "trend": {"date_histogram": {"field": "timestamp", "fixed_interval": interval,
                                         "min_doc_count": 0, "extended_bounds": {"min": since, "max": "now"}},
                      "aggs": {"crit": {"filter": {"range": {"rule.level": {"gte": 12}}}},
                               "high": {"filter": {"range": {"rule.level": {"gte": 8, "lte": 11}}}}}},
            "rules": {"terms": {"field": "rule.id", "size": 10},
                      "aggs": {"d": {"terms": {"field": "rule.description", "size": 1}},
                               "lvl": {"max": {"field": "rule.level"}},
                               "last": {"max": {"field": "timestamp"}}}},
            "srcip": {"terms": {"field": "data.srcip", "size": 10},
                      "aggs": {"lvl": {"max": {"field": "rule.level"}},
                               "r": {"terms": {"field": "rule.description", "size": 1}}}},
            # endpoints: alerts from real agents
            "agents": {"filter": {"bool": {"must_not": [{"term": {"agent.id": "000"}}]}},
                       "aggs": {"n": {"terms": {"field": "agent.name", "size": 10},
                                      "aggs": {"crit": {"filter": {"range": {"rule.level": {"gte": 12}}}}}}}},
            # network devices: syslog arrives on the manager (agent 000), location = device IP
            "devices": {"filter": {"bool": {"filter": [{"term": {"agent.id": "000"}}],
                                            "must_not": [{"terms": {"location": ["sca", "rootcheck", "syscheck", "wazuh-monitord",
                                                                                "vulnerability-detector", "syscollector"]}}]}},
                        "aggs": {"n": {"terms": {"field": "location", "size": 10},
                                       "aggs": {"crit": {"filter": {"range": {"rule.level": {"gte": 12}}}}}}}},
            "tactics": {"terms": {"field": "rule.mitre.tactic", "size": 8}},
            "groups": {"terms": {"field": "rule.groups", "size": 12,
                                 "exclude": ["sysnet", "syslog", "local", "ossec", "windows", "sophos_fw"]}},
        },
    })
    if not res:
        raise HTTPException(502, "Wazuh indexer is not reachable")

    recent = await indexer_search("wazuh-alerts-*", {
        "size": 25,
        "sort": [{"timestamp": "desc"}],
        "query": {"bool": {"filter": [{"range": {"timestamp": {"gte": since}}},
                                      {"range": {"rule.level": {"gte": 8}}}]}},
        "_source": ["timestamp", "rule.id", "rule.level", "rule.description", "rule.mitre.tactic",
                    "agent.name", "location", "data.srcip", "data.dstuser", "full_log"],
    })

    sev = {b["key"]: b["doc_count"] for b in _buckets(res, "sev")}
    total = ((res.get("hits") or {}).get("total") or {}).get("value", 0)

    names = {d.ip: d.name for d in (await db.execute(select(WazuhNetDevice))).scalars().all()}
    aggs = res.get("aggregations") or {}
    sources = [{"name": b["key"], "kind": "agent", "count": b["doc_count"], "critical": b["crit"]["doc_count"]}
               for b in aggs["agents"]["n"]["buckets"]]
    sources += [{"name": names.get(b["key"], b["key"]), "ip": b["key"], "kind": "device",
                 "count": b["doc_count"], "critical": b["crit"]["doc_count"]}
                for b in aggs["devices"]["n"]["buckets"]]
    sources.sort(key=lambda s: -s["count"])

    hits = ((recent.get("hits") or {}).get("hits") or [])
    return {
        "range": range,
        "total": total,
        "severity": {k: sev.get(k, 0) for k, _, _ in BANDS},
        "trend": [{"t": b["key_as_string"], "total": b["doc_count"],
                   "critical": b["crit"]["doc_count"], "high": b["high"]["doc_count"]}
                  for b in _buckets(res, "trend")],
        "top_rules": [{"id": b["key"], "count": b["doc_count"], "level": int(b["lvl"]["value"] or 0),
                       "description": (b["d"]["buckets"] or [{"key": ""}])[0]["key"],
                       "last": b["last"].get("value_as_string")} for b in _buckets(res, "rules")],
        "top_srcip": [{"ip": b["key"], "count": b["doc_count"], "level": int(b["lvl"]["value"] or 0),
                       "rule": (b["r"]["buckets"] or [{"key": ""}])[0]["key"]} for b in _buckets(res, "srcip")],
        "sources": sources[:12],
        "tactics": [{"name": b["key"], "count": b["doc_count"]} for b in _buckets(res, "tactics")],
        "groups": [{"name": b["key"], "count": b["doc_count"]} for b in _buckets(res, "groups")],
        "recent": [{
            "id": h["_id"],
            "index": h["_index"],
            "timestamp": s.get("timestamp"),
            "level": (s.get("rule") or {}).get("level"),
            "rule_id": (s.get("rule") or {}).get("id"),
            "description": (s.get("rule") or {}).get("description"),
            "tactics": ((s.get("rule") or {}).get("mitre") or {}).get("tactic") or [],
            "agent": (s.get("agent") or {}).get("name"),
            "source": ((s.get("agent") or {}).get("name") if (s.get("agent") or {}).get("id") != "000"
                       else names.get(s.get("location"), s.get("location"))),
            "location": s.get("location"),
            "srcip": (s.get("data") or {}).get("srcip"),
            "user": (s.get("data") or {}).get("dstuser"),
            "log": (s.get("full_log") or "")[:600],
        } for h in hits for s in [h["_source"]]],
    }
