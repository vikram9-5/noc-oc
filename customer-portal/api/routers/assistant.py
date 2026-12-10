"""
AI Assistant: a LangGraph tool-calling agent on a small local Ollama model
(qwen2.5 3B by default, CPU-only) that answers questions about the caller's
monitored infrastructure.

Tenant isolation: the tools are built per request as closures over the
caller's tenant hostgroup -- the exact same scoping rule every other router
uses (`current_user.tenant.zabbix_hostgroup`, "" = all hosts for an admin
with no tenant). The model never sees a hostgroup argument, so a prompt like
"show me the other customer's hosts" has nothing to work with.

Read-only: every tool goes through the existing read calls of
services/zabbix.py (*.get, with their caches), services/vm.py (PromQL
queries, host label pinned to a host the tenant can see), services/glpi.py
(tenant's GLPI entity) and routers/sla.py; nothing here can change anything.
The WAN/internet tool is not tenant-scoped -- same as the Dashboard card.
search_knowledge (RAG) asks rca-service's /rag/search with the same tenant
hostgroup; rca-service owns the pgvector store (see rca-service/rag_store.py).
web_search (admins only) asks rca-service's /web/search, which strips host
names/IPs, queries the internal SearXNG and does RAG over the result pages
(fetched, chunked and embedded into pgvector, see rca-service/web_rag.py) --
the one tool whose query leaves the server, so customers don't get it. The
best page passages go to the user verbatim (return_direct): the 3B model
filled the gaps in 300-char snippets with made-up steps when it rewrote them.

Response is streamed as NDJSON lines:
  {"type": "tool",  "name": "..."}   agent is calling a tool
  {"type": "token", "text": "..."}   piece of the answer
  {"type": "ping"}                   keep-alive while the CPU model thinks
  {"type": "error", "message": "..."}
  {"type": "done"}
"""
import asyncio
import difflib
import html
import json
import re
import time
from datetime import datetime
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from config import settings
from models import User
from auth import get_current_user
from services.zabbix import zabbix, categorize_device_type, host_status, get_nvr_status
from services.vm import vm
from services.glpi import glpi
from services.llm import chat_model, llm_slot

router = APIRouter(prefix="/api/assistant", tags=["assistant"])

SEVERITY = ["Not classified", "Information", "Warning", "Average", "High", "Disaster"]
TICKET_STATUS = {1: "New", 2: "Assigned", 3: "Planned", 4: "Pending", 5: "Solved", 6: "Closed"}
TICKET_PRIORITY = {1: "Very Low", 2: "Low", 3: "Medium", 4: "High", 5: "Very High", 6: "Major"}
# host_tickets: newest GLPI tickets scanned for one host's name
HOST_TICKET_SCAN = 500

# period -> (seconds back, range-query step)
METRIC_PERIODS = {"1h": (3600, "1m"), "6h": (21600, "5m"), "24h": (86400, "15m"),
                  "7d": (604800, "1h"), "30d": (2592000, "6h")}
# Every per-drive/mount "% used" item (C:, D:, /, /boot, ...). Docker's own
# /etc/hosts-style bind mounts are dropped below.
DISK_ALL_QUERY = '{__name__=~"zabbix_vfs_fs_dependent_size_.*pused", host=~"$host"}'

# Keep-alive interval: nginx's default proxy_read_timeout is 60s, and on
# this CPU the model can go quiet for longer than that while it reads tool
# output before the first answer token.
PING_SECONDS = 10
# Small talk the model may answer without a tool. Anything else answered with no
# tool call is not grounded in portal data (the 1.5B model made up a cricket
# score, 2026-12-04), so OFF_TOPIC_REPLY is sent instead.
_SMALL_TALK_RE = re.compile(
    r"^\W*(hi+|hello|hey|namaste|namaskar|good (morning|afternoon|evening|night)|thanks?|thank you|thx|"
    r"dhanyavaa?d|shukriya|ok(ay)?|bye)\b", re.I)
# "What can you do?" gets OFF_TOPIC_REPLY (it lists exactly that) with no LLM
# call: the 1.5B model wrote a minute of meaningless Hindi for it.
_CAPABILITY_RE = re.compile(
    r"^\W*(who are you|(tum|aap) kaun ho|what can you do|(tum|aap|ye|yeh) kya kar (sakte|sakta) (ho|hai)|"
    r"help|madad)\W*$", re.I)
OFF_TOPIC_REPLY = (
    "Main sirf is portal ke IT monitoring data se jawab de sakta hoon: servers, network, CCTV/NVR, "
    "tickets, SLA, past incidents/RCA aur SOPs. Jaise: \"DB01 ka CPU\", \"bikaner nvr status\", "
    "\"ticket 1234\", \"zabbix agent kaise install kare\", \"HO CCTV pehle kitni baar down hua\".")

MAX_MESSAGE_CHARS = 500
MAX_HISTORY = 6
HISTORY_ASSISTANT_CHARS = 400

SYSTEM_PROMPT = (
    "You are the AI assistant of {company}'s monitoring portal. You help the customer "
    "understand the state of their monitored IT infrastructure (servers, network devices, "
    "CCTV/NVRs, websites, internet links), its past CPU/memory/disk usage, SLA uptime, "
    "helpdesk tickets, the root cause analysis (RCA) of past problems and the SOP library "
    "(standard operating procedures).\n"
    "Rules:\n"
    "- Always use the tools to get data. Never invent hosts, problems, numbers or times.\n"
    "- If the tools do not have the answer, say so plainly.\n"
    "- For any question about an SOP, procedure, steps or how to install/configure/set up "
    "something, call search_knowledge first and answer only from what it returns. Name the "
    "SOP title and page.\n"
    "- For the live status of CCTV / NVR / cameras call nvr_search. A how-to / steps / SOP / "
    "kaise question about CCTV goes to search_knowledge instead.\n"
    "- For a server's utilization, usage, load or performance call host_metrics. For tickets "
    "or issues on one server call host_tickets. A question that asks several things (e.g. "
    "utilization AND tickets) needs every matching tool called before you answer.\n"
    "- List tickets as: number, status, alert, date. Never add fields a tool did not give.\n"
    "- If a tool says no host matches, say so and give the names it suggests. Never give "
    "numbers for a host the tools did not return.\n"
    "- web_search, if you have it, is only for general technical questions (what an error or "
    "code means, vendor how-to) that search_knowledge cannot answer, or when the user asks "
    "to search the web. Never use it for the status of hosts, NVRs, tickets or metrics. Its "
    "results are shown to the user as they are.\n"
    "- You can only read data. You cannot fix, restart, acknowledge or change anything.\n"
    "- Reply in the same language the user writes in (English, Hindi or Hinglish).\n"
    "- When the tool gives a total, state the total first, then the list.\n"
    "- Be brief: short sentences or a short bullet list. Today is {today}."
)
# Date only, not time: Ollama reuses its KV cache for an identical prompt
# prefix (system prompt + tool schemas), which saves most of the prompt
# processing on this CPU. A per-minute timestamp here broke that on every
# request; tool output already carries "open for ..." ages.


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    history: list[ChatTurn] = Field(default_factory=list)


def _fmt_age(clock: str) -> str:
    try:
        s = int(time.time()) - int(clock)
    except (TypeError, ValueError):
        return "?"
    if s < 3600:
        return f"{max(s // 60, 1)}m"
    if s < 86400:
        return f"{s // 3600}h {(s % 3600) // 60}m"
    return f"{s // 86400}d {(s % 86400) // 3600}h"


def _promql_exact(value: str) -> str:
    # Regex-escape for =~, then escape the backslashes again for the PromQL
    # double-quoted string literal.
    return re.escape(value).replace("\\", "\\\\")


def _series_stats(raw: list[dict]) -> list[tuple[dict, float, float, float]]:
    """(labels, avg, max, last) per series, skipping empty ones."""
    out = []
    for s in raw:
        vals = []
        for _, v in s.get("values", []):
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                pass
        if vals:
            out.append((s.get("metric", {}), sum(vals) / len(vals), max(vals), vals[-1]))
    return out


def _plain_text(glpi_html: str, limit: int) -> str:
    """GLPI stores rich text HTML-escaped (&#60;p&#62;...): unescape, drop tags."""
    text = html.unescape(html.unescape(str(glpi_html or "")))
    text = re.sub(r"<(br|/p|/tr|/h\d|/li)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    return text[:limit] + ("..." if len(text) > limit else "")


async def _rag_search(query: str, hostgroup: str, k: int, sources: list[str] | None = None) -> list[dict]:
    async with httpx.AsyncClient(timeout=60) as client:
        # Same tenant scope as every other tool: rca-service filters
        # stored incidents to this hostgroup ("" = admin, all hosts).
        resp = await client.post(settings.RAG_SEARCH_URL,
                                 json={"query": query[:300], "hostgroup": hostgroup, "k": k,
                                       "sources": sources or []})
    resp.raise_for_status()
    return resp.json().get("results", [])


def _format_knowledge(results: list[dict], limit: int = 400) -> str:
    exact = [r for r in results if r.get("match") == "ticket"]
    similar = [r for r in results if r.get("match") != "ticket"]
    rows = []
    # Stored text already reads "date | host | trigger | severity / GLPI
    # ticket / Outcome / Correlation / Analysis"; keep it short for the model.
    if exact:
        rows.append("Indexed incident for this ticket:")
        rows += ["- " + r["content"][:limit].replace("\n", "\n  ") for r in exact]
    if similar:
        rows.append(f"{len(similar)} similar past item(s), closest first:")
        rows += ["- " + r["content"][:limit].replace("\n", "\n  ") for r in similar]
    return "\n".join(rows)


_KNOWLEDGE_LABEL = {
    "incident_history": "Past incidents (from Zabbix history)",
    "zabbix_rca": "Past root cause analyses",
    "alert_kb": "What the alert means (Zabbix template)",
    "host_inventory": "Host details",
    "runbook": "Runbooks",
}


def _format_knowledge_direct(results: list[dict]) -> str:
    """search_knowledge output shown to the user as-is (return_direct).
    rca-service already returns a whole SOP section (every step, in order) per
    SOP hit; the rest is grouped by kind of document."""
    rows: list[str] = []
    sop_hits = [r for r in results if r.get("source") == "sop"]
    for r in sop_hits:
        meta = r.get("meta") or {}
        head, _, body = r["content"].partition("\n")
        if meta.get("title"):
            pages = meta.get("pages") or []
            sect = f"{meta.get('section') or ''} {meta.get('section_title') or ''}".strip()
            head = (f"**SOP: {meta['title']}**" + (f" > {sect}" if sect else "")
                    + (f" (page {', '.join(map(str, pages))})" if pages else ""))
        rows += [head, "", body.strip(), ""]
    groups: dict[str, list[dict]] = {}
    for r in results:
        if r.get("source") != "sop":
            groups.setdefault(r.get("source") or "", []).append(r)
    for src, items in groups.items():
        rows.append(f"**{_KNOWLEDGE_LABEL.get(src, 'Related records')}:**")
        rows += ["- " + r["content"][:900].strip().replace("\n", "\n  ") for r in items]
        rows.append("")
    return "\n".join(rows).strip()


# Hikvision HDD states that are healthy -- same rule as the template's HDD
# trigger (scripts/setup_nvr_isapi.py): idle/sleep is a spun-down disk, not a fault.
NVR_HDD_OK = {"ok", "idle", "sleep"}
NVR_STATE = {"auth_failed": "login failed", "unreachable": "not reachable"}
# Query words that name no particular NVR (English + Hinglish fillers); the
# rest are matched against NVR and camera name words ("bikaner", "lobby").
_NVR_QUERY_GENERIC = set('''
    nvr nvrs cctv camera cameras cam cams status online offline recording record recordings not hdd hdds disk
    disks harddisk uptime healthy health attention data channel channels site branch show list which all any
    total overall summary the and for how many what are working down reachable unreachable storage problem
    problems issue issues check please tell about give report current now today detail details info state
    kya hai hain band chal chalu raha rahi rahe kitne kitna kaun kaunsa sab abhi aaj batao bata wala wali
    nahi nhi dekho kaam mere mera meri mujhe hamare humare hamara hamari apne apna apni konse konsa konsi
    kaunse kaunsi kar rahe rhe raha rha hua hue chahiye karna hota hoti
'''.split())
# Question word -> live fleet list (the topics of rag_indexer's fleet-* documents)
_NVR_TOPIC_WORDS = {
    "offline": "offline", "online": "offline",
    "recording": "recording", "record": "recording", "recordings": "recording",
    "hdd": "hdd", "hdds": "hdd", "disk": "hdd", "disks": "hdd", "harddisk": "hdd", "storage": "hdd",
    "reachable": "nodata", "unreachable": "nodata", "nodata": "nodata",
}
# Common spellings that differ from the Zabbix host names
_NVR_CITY_ALIASES = {"bangalore": "bengaluru", "bombay": "mumbai", "gurgaon": "gurugram"}
# "HO" is 2 letters (and a Hindi word): only "HO NVR/CCTV/camera" or "head office"
_NVR_HO_RE = re.compile(r"\bho\s+(?:nvr|cctv|camera|cameras|office)\b|\bhead\s*office\b")


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _norm(text: str) -> str:
    # "uat-bot-mis", "UAT BOT MIS" and "UAT-BOT_MIS" are one host to a person
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _resolve_hosts(hosts: list[dict], name: str) -> tuple[list[dict], str]:
    """(matches, note) for a host name as the user typed it: part of the
    name or technical name, ignoring case and - _ . spaces. No such host:
    one close spelling is used with a note saying so; several are offered
    as suggestions in the note (no matches)."""
    q = _norm(name)
    if not q:
        return [], f"No monitored host matches '{name}'."
    keys = [(h, _norm(h.get("name")), _norm(h.get("host"))) for h in hosts]
    hits = [h for h, n, t in keys if q in n or q in t]
    if hits:
        return hits, ""
    scored = sorted(((max(difflib.SequenceMatcher(None, q, n).ratio(),
                          difflib.SequenceMatcher(None, q, t).ratio()), h) for h, n, t in keys),
                    key=lambda x: -x[0])
    close = [h for s, h in scored[:3] if s >= 0.8]
    if len(close) == 1:
        return close, f"(No exact match for '{name}'; using the closest host, {close[0]['name']}.)\n"
    if close:
        return [], f"No monitored host matches '{name}'. Did you mean: {', '.join(h['name'] for h in close)}?"
    return [], (f"No monitored device is named '{name}'. Mention a device name (e.g. DB01, Tally, CORE SWITCH), "
                "or ask about all of them (e.g. 'which servers have high CPU', 'infrastructure summary').")


_ASKS_USAGE_RE = re.compile(r"\b(utili[sz]ation|usage|cpu|memory|ram|load|performance)\b", re.I)
_ASKS_TICKETS_RE = re.compile(r"\b(tickets?|issues?|incidents?)\b", re.I)
# A plain CCTV/NVR status question goes straight to nvr_search, no LLM round:
# the 1.5B model sometimes answered it without calling a tool. Anything that
# asks how/why/history/SOP/web/tickets still goes through the model.
_NVR_DIRECT_RE = re.compile(r"\b(nvrs?|cctv|cameras?|cams?)\b", re.I)
_NVR_NOT_DIRECT_RE = re.compile(
    r"\b(web|google|internet|sop|procedure|steps?|how|kaise|kaisa|install|configure|config|setup|"
    r"why|kyu|kyun|kyon|pehle|before|history|last\s+time|rca|cause|tickets?|sla|fix|error|"
    r"ip|password|reset|meaning|matlab)\b", re.I)
# How-to / SOP questions go straight to search_knowledge (RAG on the typed
# question): the 1.5B model sent "cctv recording kaise check kare SOP" to
# nvr_search and returned nothing at all for "linux pe zabbix agent kaise daale".
_SOP_DIRECT_RE = re.compile(
    r"\b(sops?|procedures?|runbooks?|steps|kaise|how\s+to|install(?:ation)?|configure|configuration|"
    r"set\s*up|daale|daalein|lagaye|lagayein|karein|kare|"
    # 2026-12-04: SOP questions the 1.5B model sent to the wrong tool
    r"rollback|uninstall|hatana|hatane|templates?|allow|firewall|best\s+practices?|"
    r"atka|atki|atke|stuck|blackhole|karna\s+chahiye|kya\s+kare|kya\s+karu|kya\s+karein)\b", re.I)
_SOP_NOT_DIRECT_RE = re.compile(r"\b(web|google|internet\s+pe|online\s+search)\b", re.I)
# "pehle bhi hua tha?", "kitni baar", "is alert ka matlab" -> search_knowledge
# (incident_history / alert_kb documents in the RAG store)
_HISTORY_DIRECT_RE = re.compile(
    r"\b(pehle|pahle|before|history|histroy|last\s+time|kitni\s+baar|kitne\s+baar|baar\s+baar|"
    r"how\s+(many|often)|kab\s+se|recurring|repeat(ed|ing)?|dobara|phir\s+se|again|matlab|"
    r"meaning|what\s+does|kya\s+hota|kyu\s+aata|why\s+does|pichhle|pichle|pichhla|pichla|pichhli|pichli)\b", re.I)
# 2026-12-09 customer test: questions the 1.5B model answered without a tool
_WHY_RE = re.compile(r"\b(why|kyu|kyun|kyon|kyo|reason|cause|wajah|vajah)\b", re.I)
_PROBLEMS_DIRECT_RE = re.compile(r"\b(problems?|alerts?|issues?|dikkat|samasya)\b", re.I)
_RANKING_RE = re.compile(r"\b(sabse\s+(zyada|jyada|adhik)|most|top|maximum)\b", re.I)
_TICKET_WORD_RE = re.compile(r"\b(tickets?|glpi)\b", re.I)
# Words in a host question that are not a host name
_HOST_GENERIC = set('server servers host hosts usage utilization memory performance status ticket details detail '
                    'kitna kitni kitne batao bata dikhao'.split())



# ---- Device-category questions (firewall / switch / server / AP / storage / UPS) ----
# The 1.5B model sent these to random tools (Wifi APs -> CCTV status, "firewall status"
# -> old RCAs). They are answered here from live Zabbix data instead.
_DEVICE_CATS = [
    # (label, question regex, host test on its group names)
    ("Firewalls", re.compile(r"\b(firewalls?|sophos|fw\d?)\b", re.I), lambda g: any("firewall" in x for x in g)),
    ("Switches", re.compile(r"\b(switch|switches|switchon|switcho)\b", re.I), lambda g: any(x == "switch" or "switch" in x for x in g)),
    ("Access points", re.compile(r"\b(aps?|access\s*points?|wi-?fi|wireless)\b", re.I), lambda g: any(x == "ap" for x in g)),
    ("Storage", re.compile(r"\b(storage|nas|qnap|san)\b", re.I), lambda g: any(x == "storage" for x in g)),
    ("UPS", re.compile(r"\b(ups|batter(y|ies)|inverter)\b", re.I), lambda g: any(x == "ups" for x in g)),
    ("Servers", re.compile(r"\b(servers?|vms?|esxi)\b", re.I), None),
]
_TOPIC_RES = {
    "ports": (re.compile(r"\b(ports?|links?|interfaces?|cable)\b", re.I), re.compile(r"link down", re.I)),
    "disk": (re.compile(r"\b(disks?|space|full|storage|drive|volume|bhar|bhari|bhara)\b", re.I),
             re.compile(r"\bFS \[|space|disk|volume", re.I)),
    "memory": (re.compile(r"\b(memory|ram)\b", re.I), re.compile(r"memory", re.I)),
    "cpu": (re.compile(r"\b(cpu|processor|load)\b", re.I), re.compile(r"cpu|load", re.I)),
    "down": (re.compile(r"\b(down|offline|ping|reachable|unreachable|unavailable|not\s+available|band|dead)\b", re.I),
             re.compile(r"unavailable|unreachable|not reachable|no data", re.I)),
}
_DEVICE_ITEMS = re.compile(r"^(CPU utilization|Memory utilization|Disk utilization|Uptime \(hardware\)|"
                           r"Volume .*(Space used %|Status)|Disk \d+: (SMART status|Temperature)|"
                           r"Battery|Output (load|source)|Input voltage|VPN .*: status)", re.I)
_CAT_WORDS = set("""firewall firewalls sophos switch switches ap aps access point points wifi wi fi wireless storage nas
    qnap san ups battery batteries inverter server servers vm vms esxi ka ki ke ko hai hain kya status batao bata
    sab sabhi saare all are is the of my our hamare humare hamara mere mera pe par me mein koi problem problems
    issue issues kitna kitni kitne kaunse kaunsa kaunsi konse konsa which how many abhi online offline down up
    ping cpu memory ram disk space full port ports link links interface interfaces ho rahi raha rahe chal
    reachable nahi nhi aur and bhari bhara load usage""".split())


def _fmt_uptime(v: str) -> str:
    try:
        sec = int(float(v))
    except ValueError:
        return v
    return f"{sec // 86400}d {sec % 86400 // 3600}h" if sec else "unknown"


def _fmt_item(i: dict) -> str:
    name, v, u = i["name"], i.get("lastvalue", ""), i.get("units", "")
    if name.lower().startswith("uptime"):
        return f"uptime {_fmt_uptime(v)}"
    try:
        f = float(v)
        v = f"{f:.0f}" if abs(f) >= 10 or f == int(f) else f"{f:.1f}"
    except ValueError:
        pass
    if "SMART status" in name:
        return f"{name.split(':')[0]} SMART {'OK' if v == '1' else 'NOT OK (' + v + ')'}"
    if name.startswith("Volume") and name.endswith("Status"):
        return f"{name[:-len(': Status')]} {'ready' if v == '1' else 'NOT OK (' + v + ')'}"
    if name.startswith("Battery status"):
        return "battery " + {"2": "normal", "3": "LOW", "4": "DEPLETED"}.get(v, v)
    if name.startswith("Output source"):
        return "power from " + {"3": "mains (normal)", "4": "bypass", "5": "BATTERY"}.get(v, v)
    unit = "%" if u == "%" else (f" {u}" if u and u not in ("uptime",) else "")
    return f"{name.split(' (')[0]} {v}{unit}"


async def _device_answer(msg: str, hostgroup: str):
    """Answer for a device-category question, or None when the question is not one."""
    if _NVR_DIRECT_RE.search(msg):
        return None
    cats = [c for c in _DEVICE_CATS if c[1].search(msg)]
    any_device = re.search(r"\b(devices?|hosts?|machines?|equipment)\b", msg, re.I)
    if not cats and not (any_device and _TOPIC_RES["down"][0].search(msg)):
        return None
    hosts = await zabbix.get_hosts(hostgroup)
    problems = await zabbix.get_active_problems(hostgroup)
    topics = [t for t, (q, _) in _TOPIC_RES.items() if q.search(msg)]
    if "ports" in topics and "down" in topics:
        topics.remove("down")
    if cats and cats[0][0] == "Storage" and "disk" in topics and not re.search(r"\b(disk|disks)\b", msg, re.I):
        pass

    def groups(h):
        return [g["name"].lower() for g in h.get("hostgroups", [])]

    if cats:
        label, _, test = cats[0]
        if test is None:
            sel = [h for h in hosts if categorize_device_type([g["name"] for g in h.get("hostgroups", [])]) == "Servers"]
        else:
            sel = [h for h in hosts if test(groups(h))]
    else:
        label, sel = "Devices", list(hosts)
    if not sel:
        return f"No {label if label == 'UPS' else label.lower()} are monitored in your account."

    # A device named in the question ("firewall 2", "AP 5", "core switch", "DB02")
    named_words = {w for w in _words(msg) if w not in _CAT_WORDS and w not in _NVR_QUERY_GENERIC}
    named = [h for h in sel if named_words & _words(h["name"])] if named_words else []
    if label == "Servers" and named:
        return None          # one server: host_metrics / check_host already answer it well
    if named:
        sel = named

    def own_probs(h):
        out = [p for p in problems if any(x.get("host") == h.get("host") for x in p.get("hosts", []))]
        pats = [_TOPIC_RES[t][1] for t in topics if t != "down" or not cats]
        if pats:
            out = [p for p in out if any(r.search(p.get("name", "")) for r in pats)]
        return sorted(out, key=lambda p: -int(p.get("severity", 0)))

    items_by_host: dict[str, list] = {}
    if label in ("Firewalls", "Storage", "UPS") or (named and label != "Access points"):
        try:
            items = await zabbix._call("item.get", {
                "hostids": [h["hostid"] for h in sel[:10]], "output": ["hostid", "name", "lastvalue", "units", "lastclock"],
                "filter": {"status": 0}, "sortfield": "name"})
        except Exception:
            items = []
        for i in items:
            if (_DEVICE_ITEMS.search(i["name"]) and time.time() - int(i.get("lastclock") or 0) < 1800
                    and not (i["name"].lower().startswith("uptime") and i.get("lastvalue") in ("0", ""))):
                items_by_host.setdefault(i["hostid"], []).append(i)

    st, why = {}, {}
    for h in sel:
        v = host_status(h)
        if v == "down" and items_by_host.get(h["hostid"]):
            v, why[h["hostid"]] = "up", " (data arriving; ping not answered / some SNMP requests time out)"
        elif v == "down":
            bad = [i for i in h.get("interfaces", []) if i.get("available") == "2"]
            kind = {"1": "Zabbix agent", "2": "SNMP", "3": "IPMI", "4": "JMX"}.get(bad[0].get("type"), "") if bad else ""
            r = [f"{kind} not responding"] if kind else []
            if h.get("_icmpping") == "0":
                r.append("no ping reply")
            elif h.get("_icmpping") == "1":
                r.append("ping OK")
            why[h["hostid"]] = f" ({', '.join(r)})" if r else ""
        st[h["hostid"]] = v
    down = [h for h in sel if st[h["hostid"]] == "down"]
    only_down = bool(topics == ["down"] or (not cats and any_device))
    stamp = datetime.now().strftime('%d-%b %H:%M')
    rows = [f"{label} (live, {stamp}): {len(sel)} {'matching' if named else 'monitored'}, {len(sel) - len(down)} up, {len(down)} down"
            + (" -- " + ", ".join(h["name"] for h in down[:25]) if down else "")]
    shown = 0
    for h in sorted(sel, key=lambda h: (st[h["hostid"]] != "down", -len(own_probs(h)), h["name"])):
        pr = own_probs(h)
        if only_down and st[h["hostid"]] != "down":
            continue
        if topics and not pr and not named and not items_by_host.get(h["hostid"]) and st[h["hostid"]] != "down":
            continue
        if not topics and not named and not pr and st[h["hostid"]] == "up" and len(sel) > 6 \
                and not items_by_host.get(h["hostid"]):
            continue
        shown += 1
        if shown > 15:
            rows.append("... more; ask about one device by name.")
            break
        ip = next((i.get("ip") for i in h.get("interfaces", []) if i.get("ip")), "-")
        line = f"\n{h['name']} ({ip}): {st[h['hostid']].upper()}{why.get(h['hostid'], '')}"
        its = items_by_host.get(h["hostid"], [])
        vpn = [i for i in its if i["name"].startswith("VPN ")]
        rest = [i for i in its if not i["name"].startswith("VPN ")]
        if rest:
            line += "\n  " + ", ".join(_fmt_item(i) for i in rest)
        if vpn:
            off = [i["name"][4:].split(":")[0] for i in vpn if i.get("lastvalue") != "1"]
            line += f"\n  VPN tunnels: {len(vpn) - len(off)} active, {len(off)} inactive" + \
                    (f" ({', '.join(off[:8])})" if off else "")
        ft = [t for t in topics if t != "down" or not cats]
        what = f" about {'/'.join(ft)}" if ft else ""
        line += f"\n  open problems{what}: {len(pr)}"
        if label == "Switches" and "ports" in topics and pr:
            ports = [re.sub(r"^.*Interface ([^(:]+).*$", r"\1", p.get("name", "")) for p in pr
                     if "link down" in p.get("name", "").lower()]
            if ports:
                line += f" -- ports down: {', '.join(ports[:20])}"
                pr = [p for p in pr if "link down" not in p.get("name", "").lower()]
        for p in pr[:5]:
            line += f"\n  - [{SEVERITY[int(p.get('severity', 0))]}] {p.get('name', '?')} (open for {_fmt_age(p.get('clock'))})"
        rows.append(line)
    if not cats:
        try:
            nv = [r for r in await get_nvr_status(hostgroup) if r["state"] != "ok"]
        except Exception:
            nv = []
        if nv:
            rows.append(f"\nNVRs not reachable by monitoring (the device may still answer ping): {len(nv)}")
            rows += [f"- {r['name']} ({NVR_STATE.get(r['state'], r['state'])})" for r in nv[:25]]
            shown += 1
    if shown == 0:
        if topics:
            rows.append(f"\nNo open {'/'.join(topics)} problems on {label.lower()}.")
        else:
            rows.append(f"\nAll {label.lower()} are up with no open problems.")
    elif not named and not topics and len(sel) > 6:
        rows.append("\n(Devices that are up with no open problems are not listed.)")
    return "\n".join(rows)


# ======================= 2026-12-09 evaluation fixes =======================
_HEALTH_RE = re.compile(
    r"\b(health|healthy|safe|overall|overview\s+of\s+(all|the|my|our)|all\s+devices|summary|business|sab\s+theek|sab\s+thik|everything\s+ok|kya\s+haal|"
    r"contact\s+(my|our|the)?\s*it|immediate\s+attention|require\s+attention|need\s+attention|"
    r"top\s+(3|three|teen)\s+(problems|issues)|critical\s+service|service\s+down|status\s+of\s+(our|my)\s+infra|"
    r"infrastructure\s+status|infra\s+status|daily)\b", re.I)
_METRIC_WORD_RE = re.compile(r"\b(cpu|ram|memory|disk|disks|performance|utili[sz]ation|degradation|trends?|"
                             r"correlate|abnormal|capacity)\b", re.I)
_SEV_TXT = ["Not classified", "Information", "Warning", "Average", "High", "Disaster"]


def _tenant_host_named(msg: str, hosts: list[dict]) -> bool:
    """True when the question names one of the tenant's hosts (a host-name word typed)."""
    host_words = set()
    for h in hosts:
        host_words |= {w for w in _words(h.get("name", "")) | _words(h.get("host", "")) if len(w) >= 3}
    generic = _NVR_QUERY_GENERIC | _HOST_GENERIC | _CAT_WORDS | {
        "server", "servers", "windows", "linux", "infrastructure", "infra", "network", "data", "new", "rack",
        "generic", "device", "devices", "site", "link", "core", "sysnet", "host", "hosts", "today", "yesterday"}
    return bool({w for w in _words(msg) if len(w) >= 3 and w not in generic} & host_words)


async def _health_summary(msg: str, user, by_name: dict) -> str:
    hostgroup = user.tenant.zabbix_hostgroup if user.tenant else ""
    hosts = await zabbix.get_hosts(hostgroup)
    problems = await zabbix.get_active_problems(hostgroup)
    down = []
    for h in hosts:
        if host_status(h) == "down":
            down.append((h["name"], categorize_device_type([g["name"] for g in h.get("hostgroups", [])])))
    sev = {i: 0 for i in range(6)}
    for p in problems:
        sev[int(p.get("severity", 0))] += 1
    crit = sorted([p for p in problems if int(p.get("severity", 0)) >= 4],
                  key=lambda p: (-int(p.get("severity", 0)), -int(p.get("clock", 0))))
    sites_down = [p for p in problems if re.search(r"website down|unreachable", p.get("name", ""), re.I)
                  and "CCTV" not in (p.get("hosts") or [{}])[0].get("name", "")]
    try:
        nvr_bad = [r for r in await get_nvr_status(hostgroup) if r["state"] != "ok"]
    except Exception:
        nvr_bad = []
    links = []
    if "internet_links" in by_name:
        try:
            links = await zabbix.get_wan_links()
        except Exception:
            links = []
    links_down = [w for w in links if str(w.get("status", "")).lower() not in ("up",)]
    tk = None
    if "tickets_overview" in by_name:
        try:
            tk = await glpi.get_ticket_breakdown(user.tenant.glpi_entity_id if user.tenant else 0)
        except Exception:
            tk = None

    level = "OK"
    if sev[5] or any(t in ("Servers", "Firewalls", "Switches", "Storage") for _, t in down) or sites_down:
        level = "NEEDS ATTENTION"
    elif sev[4]:
        level = "WATCH"
    stamp = datetime.now().strftime("%d-%b-%Y %H:%M IST")
    rows = [f"Infrastructure summary ({stamp}) -- overall: {level}", ""]
    rows.append(f"- Devices: {len(hosts)} monitored, {len(down)} not responding"
                + (": " + ", ".join(f"{n} ({t})" for n, t in down[:8]) if down else "."))
    if nvr_bad:
        rows.append(f"- CCTV: {len(nvr_bad)} NVRs cannot be reached by monitoring.")
    rows.append(f"- Open alerts: {len(problems)} -- critical (Disaster) {sev[5]}, high {sev[4]}, "
                f"medium {sev[3]}, low {sev[2] + sev[1]}.")
    if sites_down:
        rows.append("- Websites/services down: " + ", ".join(sorted({(p.get('hosts') or [{}])[0].get('name', '?') for p in sites_down})) + ".")
    if links:
        rows.append(f"- Internet links: {len(links) - len(links_down)} of {len(links)} up"
                    + (" (down: " + ", ".join(w.get('link_name', '?') for w in links_down) + ")" if links_down else "") + ".")
    if tk:
        rows.append(f"- Helpdesk tickets: {tk['open']} open, {tk['overdue']} past their resolve-by time.")
    rows += ["", "Top 3 issues right now:"]
    for i, p in enumerate(crit[:3], 1):
        host = (p.get("hosts") or [{}])[0].get("name", "?")
        rows.append(f"{i}. {host}: {p.get('name', '?')} [{_SEV_TXT[int(p.get('severity', 0))]}, open {_fmt_age(p.get('clock'))}]")
    if not crit:
        rows.append("None -- no high or critical alerts are open.")
    rows.append("")
    if level == "OK":
        rows.append("In short: everything important is running; no action needed now.")
    else:
        rows.append("In short: the business is running, but the items above need your IT team. "
                    + ("Yes, please contact your IT team about the critical items." if level == "NEEDS ATTENTION"
                       else "Keep an eye on the high-priority items."))
    if re.search(r"\b(safe|secure|security|hack)", msg, re.I):
        rows.append("Note: this is based on monitoring data (availability, performance, alerts). "
                    "Security-event data is not connected to this assistant, so it cannot confirm security.")
    return "\n".join(rows)


async def _fleet_metrics(msg: str, hostgroup: str) -> str:
    hosts = await zabbix.get_hosts(hostgroup)
    by_tech = {h["host"]: h["name"] for h in hosts}
    want = [m for m, r in (("CPU", r"\bcpu|processor|load"), ("Memory", r"\b(ram|memory)"),
                           ("Disk", r"\b(disk|disks|drive|space|storage|full)")) if re.search(r, msg, re.I)]
    if not want:
        want = ["CPU", "Memory", "Disk"]
    back = 604800 if re.search(r"\b(7\s*days?|week|7d|hafte|saat\s+din)", msg, re.I) else 86400
    period = "7 days" if back == 604800 else "24 h"
    step = "1h" if back == 604800 else "15m"
    th = re.search(r"(above|over|more\s+than|>|se\s+zyada)\s*(\d{1,3})\s*%?|(\d{1,3})\s*%\s*(se\s+)?(above|zyada|over)", msg, re.I)
    thr = float(th.group(2) or th.group(3)) if th else None
    forecast = re.search(r"\b(next|agle|forecast|predict|will|may|future|run\s+out|full\s+in)\b", msg, re.I) and "Disk" in want
    end = int(time.time())
    queries = {"CPU": settings.VM_QUERY_CPU, "Memory": settings.VM_QUERY_MEMORY, "Disk": DISK_ALL_QUERY}
    rows = [f"Server performance, last {period} (live from monitoring, {datetime.now().strftime('%d-%b %H:%M')}):"]
    for m in want:
        try:
            raw = await vm.query_range(queries[m].replace("$host", ".*"), end - 2 * back, end, step)
        except Exception:
            rows.append(f"\n{m}: metrics database did not respond.")
            continue
        series = []
        for sr in raw:
            tech = sr.get("metric", {}).get("host", "")
            if tech not in by_tech:
                continue                    # tenant scope: only this customer's hosts
            metric = sr.get("metric", {}).get("__name__", "")
            if m == "Disk" and "_etc_" in metric:
                continue
            pts = []
            for t, v in sr.get("values", []):
                try:
                    pts.append((float(t), float(v)))
                except (TypeError, ValueError):
                    pass
            cur = [v for t, v in pts if t >= end - back]
            prev = [v for t, v in pts if t < end - back]
            if not cur:
                continue
            label = by_tech[tech] + (f" {_drive_name(metric)}" if m == "Disk" else "")
            series.append((label, cur[-1], sum(cur) / len(cur), max(cur),
                           (sum(prev) / len(prev)) if prev else None, pts))
        if thr is not None:
            series = [x for x in series if x[1] > thr]
        series.sort(key=lambda x: -x[1])
        head = f"\n{m}" + (f" above {thr:.0f}% now" if thr is not None else " -- highest first")
        rows.append(head + f" ({len(series)} shown):" if thr is not None else head + ":")
        if not series:
            rows.append("  none")
        for label, now_v, avg, peak, pavg, pts in series[:10]:
            line = f"  {label}: now {now_v:.0f}%, avg {avg:.0f}%, peak {peak:.0f}%"
            if pavg is not None:
                d = avg - pavg
                line += f", vs previous {period}: {'+' if d >= 0 else ''}{d:.0f} pts"
            if forecast and m == "Disk" and len(pts) >= 6:
                xs = [t for t, _ in pts]; ys = [v for _, v in pts]
                mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
                den = sum((x - mx) ** 2 for x in xs)
                slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else 0
                if slope > 0 and now_v < 100:
                    days = (100 - now_v) / (slope * 86400)
                    line += f" -> ESTIMATE: full in ~{days:.0f} days at the current rate" if days < 60 else " -> growing slowly (not full within 60 days)"
                else:
                    line += " -> not growing"
            rows.append(line)
    if forecast:
        rows.append("\nForecasts are estimates from the recent growth rate, not confirmed facts.")
    rows.append("Note: trend graphs (Grafana) are not available in this chat; figures come from the same monitoring data.")
    return "\n".join(rows)


_GLPI_PRIO = {1: "Very low", 2: "Low", 3: "Medium", 4: "High", 5: "Very high", 6: "Major"}
_GLPI_STATUS = {1: "New", 2: "Assigned", 3: "Planned", 4: "Pending", 5: "Solved", 6: "Closed"}
_TICKET_CTX_RE = re.compile(r"\b(tickets?|incidents?|glpi|helpdesk|sla|p[1-4])\b", re.I)


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


async def _glpi_answer(msg: str, user) -> str | None:
    if not _TICKET_CTX_RE.search(msg) or re.search(r"\b\d{3,}\b", msg):
        return None
    if re.search(r"\b(create|raise|make|bana|banao|banado|kholo|log\s+an?|open\s+an?)\b.{0,20}\b(ticket|incident)", msg, re.I):
        return ("Creating tickets is not available in this assistant (it only reads data). "
                "Please raise the ticket in the helpdesk portal, or ask your IT team. "
                "Note: critical monitoring alerts already open a ticket automatically.")
    kind = None
    if re.search(r"\b(breach|breached|overdue|past\s+due|missed|crossed)\b", msg, re.I):
        kind = "overdue"
    elif re.search(r"\bp[1-4]\b|priority|urgent", msg, re.I):
        kind = "priority"
    elif re.search(r"\b(assigned|assignee|engineer|technician|kisko|who\s+is\s+working)\b", msg, re.I):
        kind = "assignee"
    else:
        age = re.search(r"(more\s+than|over|older\s+than|>|se\s+zyada|pending\s+for)\s*(\d+)?\s*(h|hrs?|hours?|ghante|days?|din)", msg, re.I)
        if age:
            kind = "age"
        elif re.search(r"\b(how\s+many|kitne|kitni|count|number\s+of|total)\b|open\s+tickets|tickets?\s+(open|khule)", msg, re.I):
            kind = "count"
    if not kind:
        return None
    ent = user.tenant.glpi_entity_id if user.tenant else 0
    tickets = await glpi.get_tickets(ent or 0, limit=500)
    now = datetime.now()
    open_t = [t for t in tickets if _int(t.get("status"), 1) not in (5, 6)]

    def line(t):
        pr = _GLPI_PRIO.get(_int(t.get("priority")), str(t.get("priority")))
        st = _GLPI_STATUS.get(_int(t.get("status")), str(t.get("status")))
        ttr = f", resolve-by {t['time_to_resolve'][:16]}" if t.get("time_to_resolve") else ""
        return f"- #{t.get('id')} [{pr}, {st}] {t.get('name', '')[:110]} (opened {str(t.get('date') or t.get('date_creation'))[:16]}{ttr})"

    def overdue(t):
        try:
            return t.get("time_to_resolve") and datetime.fromisoformat(t["time_to_resolve"].replace(" ", "T")) < now
        except ValueError:
            return False

    if kind == "count":
        b = await glpi.get_ticket_breakdown(ent or 0)
        return (f"Helpdesk tickets (latest {b['total']} checked): {b['open']} open, {b['pending']} pending, "
                f"{b['resolved']} solved/closed, {b['overdue']} open past their resolve-by time.")
    if kind == "overdue":
        sel = sorted([t for t in open_t if overdue(t)], key=lambda t: t["time_to_resolve"])
        head = f"Open tickets past their resolve-by (SLA) time: {len(sel)}"
    elif kind == "priority":
        p12 = [t for t in open_t if _int(t.get("priority")) >= 4]
        p1 = [t for t in p12 if _int(t.get("priority")) >= 5]
        p2 = [t for t in p12 if _int(t.get("priority")) == 4]
        out = [f"Open tickets by priority (P1 = Very high/Major, P2 = High): P1 {len(p1)}, P2 {len(p2)}, "
               f"other {len(open_t) - len(p12)}."]
        out += ["\nP1:"] + ([line(t) for t in p1[:15]] or ["- none"])
        out += ["\nP2:"] + ([line(t) for t in p2[:15]] or ["- none"])
        return "\n".join(out)
    elif kind == "age":
        a = re.search(r"(\d+)\s*(h|hrs?|hours?|ghante|days?|din)", msg, re.I)
        hrs = 24
        if a:
            hrs = int(a.group(1)) * (24 if a.group(2).lower().startswith(("d", "din")) else 1)
        cut = now.timestamp() - hrs * 3600
        def opened(t):
            try:
                return datetime.fromisoformat(str(t.get("date") or t.get("date_creation")).replace(" ", "T")).timestamp()
            except ValueError:
                return now.timestamp()
        sel = sorted([t for t in open_t if opened(t) < cut], key=opened)
        head = f"Open tickets older than {hrs} h: {len(sel)}"
    else:  # assignee
        oldest = min((str(t.get("date") or t.get("date_creation")) for t in open_t), default=now.strftime("%Y-%m-%d"))
        try:
            who = await glpi.get_ticket_assignees(ent or 0, oldest[:19])
        except Exception:
            who = {}
        out = [f"Assignment of the {len(open_t)} open tickets:"]
        for t in open_t[:15]:
            tech, grp = who.get(_int(t.get("id")), ("", ""))
            out.append(line(t) + f" -> {tech or grp or 'not assigned yet'}")
        return "\n".join(out)
    return "\n".join([head] + [line(t) for t in sel[:20]] + (["... more"] if len(sel) > 20 else []))


# ================= 2026-12-09 round 2: correlation, RCA, recurrence =================
_ZBX_TITLE_RE = re.compile(r"^\[Zabbix\]\s*(.+?)\s*\(([^)]*)\):\s*(.+?)\s*$")
_EVENT_ID_RE = re.compile(r"Event\s*ID\D{0,20}(\d+)", re.I)


def _nk(v: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (v or "").lower())


async def _alerts_and_tickets(user):
    hostgroup = user.tenant.zabbix_hostgroup if user.tenant else ""
    ent = user.tenant.glpi_entity_id if user.tenant else 0
    problems = await zabbix.get_active_problems(hostgroup)
    oldest_alert = min((int(p.get("clock", 0)) for p in problems), default=int(time.time()))
    tickets, oldest_ticket = [], None
    for off in range(0, 3000, 500):
        page = await glpi.get_tickets(ent or 0, limit=500, offset=off)
        tickets += page
        if len(page) < 500:
            oldest_ticket = None                       # reached the beginning of the history
            break
        oldest_ticket = str(page[-1].get("date") or page[-1].get("date_creation"))[:19]
        try:
            if datetime.fromisoformat(oldest_ticket.replace(" ", "T")).timestamp() < oldest_alert - 3600:
                break
        except ValueError:
            break
    hosts = {_nk(h["name"]) for h in await zabbix.get_hosts(hostgroup)}
    by_event, by_key = {}, {}
    for t in tickets:
        m = _ZBX_TITLE_RE.match(t.get("name") or "")
        if m and _nk(m.group(1)) not in hosts:
            continue                                   # another customer's device
        ev = _EVENT_ID_RE.search(html.unescape(str(t.get("content") or "")))
        if ev:
            by_event.setdefault(ev.group(1), []).append(t)
        if m:
            by_key.setdefault((_nk(m.group(1)), _nk(m.group(3))), []).append(t)
    own_tickets = [t for t in tickets if not _ZBX_TITLE_RE.match(t.get("name") or "")
                   or _nk(_ZBX_TITLE_RE.match(t["name"]).group(1)) in hosts]

    def ticket_for(p):
        host = (p.get("hosts") or [{}])[0].get("name", "")
        cands = by_event.get(str(p.get("eventid")), []) or by_key.get((_nk(host), _nk(p.get("name"))), [])
        return sorted(cands, key=lambda t: -_int(t.get("id")))
    def checked(p):
        """'' when the ticket history covers this alert's start, else the date it was checked back to."""
        if not oldest_ticket:
            return ""
        try:
            start = datetime.fromisoformat(oldest_ticket.replace(" ", "T")).timestamp()
        except ValueError:
            return ""
        return oldest_ticket[:10] if int(p.get("clock", 0)) < start else ""
    ticket_for.checked = checked
    return problems, own_tickets, ticket_for


def _tline(t) -> str:
    return (f"#{t.get('id')} ({_GLPI_STATUS.get(_int(t.get('status')), t.get('status'))}, "
            f"{_GLPI_PRIO.get(_int(t.get('priority')), t.get('priority'))} priority)")


async def _correlate(msg: str, user) -> str:
    problems, tickets, ticket_for = await _alerts_and_tickets(user)
    stamp = datetime.now().strftime("%d-%b %H:%M")
    problems.sort(key=lambda p: (-int(p.get("severity", 0)), -int(p.get("clock", 0))))
    is_open = lambda t: _int(t.get("status"), 1) not in (5, 6)
    linked = {}
    for p in problems:
        linked[p["eventid"]] = ticket_for(p)
    if re.search(r"tickets?\s+(that|which)?\s*(have|has)?\s*no\s+matching|tickets?\s+without|no\s+matching\s+(monitoring\s+)?alerts?", msg, re.I):
        active_keys = {(_nk((p.get("hosts") or [{}])[0].get("name", "")), _nk(p.get("name"))) for p in problems}
        active_ids = {str(p.get("eventid")) for p in problems}
        rows = [f"Open tickets with no matching open monitoring alert ({stamp}):"]
        manual, cleared = [], []
        for t in [t for t in tickets if is_open(t)]:
            m = _ZBX_TITLE_RE.match(t.get("name") or "")
            ev = _EVENT_ID_RE.search(html.unescape(str(t.get("content") or "")))
            if not m:
                manual.append(t)
            elif not ((ev and ev.group(1) in active_ids) or (_nk(m.group(1)), _nk(m.group(3))) in active_keys):
                cleared.append(t)
        rows.append(f"\nConfirmed -- alert already cleared in monitoring, ticket still open ({len(cleared)}): these can be reviewed for closure.")
        rows += [f"- {_tline(t)} {t.get('name', '')[9:110]}" for t in cleared[:15]] or ["- none"]
        rows.append(f"\nTickets raised manually, not from a monitoring alert ({len(manual)}):")
        rows += [f"- {_tline(t)} {t.get('name', '')[:100]}" for t in manual[:10]] or ["- none"]
        return "\n".join(rows)
    if re.search(r"without\s+(a\s+|any\s+|corresponding\s+)*tickets?|no\s+tickets?|not\s+ticketed", msg, re.I):
        miss = [p for p in problems if not linked[p["eventid"]] and not ticket_for.checked(p)]
        unchecked = [p for p in problems if not linked[p["eventid"]] and ticket_for.checked(p)]
        rows = [f"Open alerts with no helpdesk ticket ({stamp}): {len(miss)} of {len(problems)}"]
        by_sev = {}
        for p in miss:
            by_sev.setdefault(int(p.get("severity", 0)), []).append(p)
        for sv in sorted(by_sev, reverse=True):
            rows.append(f"\n{_SEV_TXT[sv]} ({len(by_sev[sv])}):")
            for p in by_sev[sv][:8]:
                rows.append(f"- {(p.get('hosts') or [{}])[0].get('name', '?')}: {p.get('name')} (open {_fmt_age(p.get('clock'))})")
            if len(by_sev[sv]) > 8:
                rows.append(f"  ... {len(by_sev[sv]) - 8} more")
        if unchecked:
            rows.append(f"\nNot decided: {len(unchecked)} alerts started before the checked ticket history "
                        f"({ticket_for.checked(unchecked[0])}); a ticket may exist from before then.")
        rows.append("\nNote: tickets are opened automatically only for alerts that stay open past the action delay; "
                    "low-severity alerts (e.g. port speed changes) may not create tickets by design.")
        return "\n".join(rows)
    if re.search(r"grafana|performance|trend|metric|cpu|memory", msg, re.I):
        hostgroup = user.tenant.zabbix_hostgroup if user.tenant else ""
        now = await _now_metrics(hostgroup)
        rows = ["Performance vs open alerts (Grafana itself is not connected to this chat; "
                "the same monitoring metrics are used):"]
        hot = sorted(((n, v) for n, v in now.items() if (v.get("cpu") or 0) >= 80 or (v.get("mem") or 0) >= 85
                      or max(v.get("disk", {}).values() or [0]) >= 90), key=lambda x: x[0])
        for n, v in hot[:12]:
            al = [p for p in problems if (p.get("hosts") or [{}])[0].get("name") == n
                  and re.search(r"cpu|memory|space|disk|FS \[", p.get("name", ""), re.I)]
            dk = ", ".join(f"{d} {x:.0f}%" for d, x in sorted(v.get("disk", {}).items()) if x >= 90)
            rows.append(f"- {n}: CPU {v.get('cpu', 0):.0f}%, memory {v.get('mem', 0):.0f}%" + (f", disk {dk}" if dk else "")
                        + f" -> {len(al)} matching open alert(s)" + ("" if al else " (no alert: below the alert threshold/duration)"))
        if not hot:
            rows.append("- No server is currently above 80% CPU, 85% memory or 90% disk.")
        return "\n".join(rows)
    if re.search(r"compare|status|resolved|closed", msg, re.I):
        rows = [f"Monitoring alert vs helpdesk ticket status ({stamp}):"]
        ok, mismatch = 0, []
        for p in problems:
            ts = linked[p["eventid"]]
            if ts and not is_open(ts[0]):
                mismatch.append((p, ts[0]))
            elif ts:
                ok += 1
        active_ids = {str(p.get("eventid")) for p in problems}
        active_keys = {(_nk((p.get("hosts") or [{}])[0].get("name", "")), _nk(p.get("name"))) for p in problems}
        cleared = []
        for t in [t for t in tickets if is_open(t)]:
            m = _ZBX_TITLE_RE.match(t.get("name") or "")
            ev = _EVENT_ID_RE.search(html.unescape(str(t.get("content") or "")))
            if m and not ((ev and ev.group(1) in active_ids) or (_nk(m.group(1)), _nk(m.group(3))) in active_keys):
                cleared.append(t)
        rows.append(f"- Alert open and ticket open (consistent): {ok}")
        rows.append(f"- Alert still OPEN but its ticket is solved/closed (problem came back or ticket closed early): {len(mismatch)}")
        rows += [f"    {(p.get('hosts') or [{}])[0].get('name')}: {p.get('name')} -> ticket {_tline(t)}" for p, t in mismatch[:8]]
        rows.append(f"- Alert RESOLVED in monitoring but ticket still open (can be reviewed for closure): {len(cleared)}")
        rows += [f"    {_tline(t)} {t.get('name', '')[9:100]}" for t in cleared[:8]]
        rows.append(f"- Open alerts with no ticket: {sum(1 for p in problems if not linked[p['eventid']] and not ticket_for.checked(p))}"
                    " (mostly low/medium alerts that do not open tickets by design)")
        rows.append("\nResolved means: monitoring no longer sees the problem AND the ticket is solved/closed. "
                    "Only both together confirm an incident is fully resolved.")
        return "\n".join(rows)
    # default: critical alerts -> their tickets
    crit = [p for p in problems if int(p.get("severity", 0)) >= 4] or problems[:10]
    rows = [f"Critical/high alerts and their helpdesk tickets ({stamp}):"]
    for p in crit[:15]:
        ts = linked[p["eventid"]]
        rows.append(f"- [{_SEV_TXT[int(p.get('severity', 0))]}] {(p.get('hosts') or [{}])[0].get('name', '?')}: {p.get('name')}"
                    f" -> " + (f"ticket {_tline(ts[0])}" if ts else
                               (f"no ticket found since {ticket_for.checked(p)} (the alert is older; earlier tickets not checked)"
                                if ticket_for.checked(p) else "NO ticket found")))
    if len(crit) > 15:
        rows.append(f"... {len(crit) - 15} more critical/high alerts")
    return "\n".join(rows)


async def _now_metrics(hostgroup: str) -> dict:
    hosts = await zabbix.get_hosts(hostgroup)
    by_tech = {h["host"]: h["name"] for h in hosts}
    out: dict[str, dict] = {}
    for key, q in (("cpu", settings.VM_QUERY_CPU), ("mem", settings.VM_QUERY_MEMORY), ("disk", DISK_ALL_QUERY)):
        try:
            res = await vm.query(q.replace("$host", ".*"))
        except Exception:
            res = []
        for sr in res:
            tech = sr.get("metric", {}).get("host", "")
            if tech not in by_tech:
                continue
            try:
                v = float(sr["value"][1])
            except (KeyError, TypeError, ValueError, IndexError):
                continue
            d = out.setdefault(by_tech[tech], {"disk": {}})
            if key == "disk":
                metric = sr.get("metric", {}).get("__name__", "")
                if "_etc_" not in metric:
                    d["disk"][_drive_name(metric)] = v
            else:
                d[key] = v
    return out


async def _rca_lines(host_objs: list[dict], days: int = 7, topic: str = "", limit: int = 2, strict: bool = False) -> list[str]:
    try:
        events = await zabbix.get_rca_events([h["hostid"] for h in host_objs], int(time.time()) - days * 86400)
    except Exception:
        return ["  (RCA history not available right now)"]
    if topic:
        on = [e for e in events if re.search(topic, e.get("name", ""), re.I)]
        events = on if (on or strict) else events
    out = []
    for e in events[:limit]:
        msg = e["rca"][0]
        msg = re.sub(r"^\[RCA-Bot\]\s*(\(reused[^)]*\)\s*)?", "", msg)
        msg = re.sub(r"^\[RCA\]\s*", "Correlation: ", msg)
        msg = " ".join(msg.split())[:330]
        st = "resolved" if e.get("r_eventid", "0") != "0" else "still open"
        out.append(f"  Probable cause (AI analysis of '{e.get('name')}', {_fmt_age(e.get('clock'))} ago, {st}): {msg}")
    return out or ["  No root-cause analysis recorded for this device yet."]


_L1_STEPS = [
    (r"memory", "Memory high: check top processes (Task Manager / top) and which one keeps growing; check for "
                "a memory leak or stuck job; restart the service only in an approved window; if usage stays >90% for days, plan more RAM."),
    (r"space|FS \[|disk", "Disk filling: find the largest folders (WinDirStat / du -sh); clear temp, old logs and old "
                          "backups as per policy; move backups off the data drive; extend the volume if needed."),
    (r"unreachable|unavailable|not reachable|no data|ping", "Device unreachable: ping + traceroute from the site; check power and LEDs; "
                                                         "check the switch port / uplink and the site internet link; for NVRs try the web login."),
    (r"link down", "Port link down: confirm whether the port is in use; reseat/replace the cable; if the port is intentionally unused, "
                   "ask L2 to mark it as expected so it stops alerting."),
    (r"website", "Website down: open the URL from outside the network; check DNS, SSL expiry and the web service on the server."),
    (r"cpu", "CPU high: identify the process; check scheduled jobs, backups and antivirus scans at that time; check if it is recurring."),
    (r"not recording|camera", "Camera not recording / offline: check the camera power (PoE) and cable; check the NVR recording schedule and HDD."),
    (r"hdd", "NVR HDD fault: check that the disk is detected in the NVR; reseat or replace the HDD; recordings may be missing until fixed."),
]


async def _ops_answer(msg: str, user, by_name: dict):
    """Fleet-level analysis questions that name no device. Returns (tool, text) or None."""
    hostgroup = user.tenant.zabbix_hostgroup if user.tenant else ""
    has_glpi = "tickets_overview" in by_name
    hosts = await zabbix.get_hosts(hostgroup)
    named = _tenant_host_named(msg, hosts)
    m = msg.lower()

    # ---- alert <-> ticket correlation ----
    if has_glpi and (re.search(r"(ticket|glpi|incident).{0,60}(alert|zabbix|monitoring|problem)|"
                               r"(alert|zabbix|monitoring|problem).{0,60}(ticket|glpi)|"
                               r"correlat\w*.{0,40}(incident|alert|zabbix)|"
                               r"incident\s+(has\s+been|is|was)\s+resolved", m)):
        return "alert_ticket_correlation", await _correlate(msg, user)
    if named:
        return None

    # ---- how many servers/devices up and down ----
    if re.search(r"\b(how\s+many|kitne|count|number\s+of)\b", m) and re.search(r"\b(up|down|online|offline)\b", m) \
            and any(c[1].search(msg) for c in _DEVICE_CATS) :
        dev = await _device_answer(msg, hostgroup)
        if dev:
            return "device_status", dev

    # ---- alerts per host ranking ----
    if re.search(r"(maximum|most|highest|sabse\s+zyada)\s+(number\s+of\s+)?(alerts|problems|alarms)", m) or \
            re.search(r"generated\s+the\s+(maximum|most)", m):
        return "alert_ranking", await _alert_ranking(msg, hostgroup, hosts)

    # ---- recurring / false positive ----
    if re.search(r"false.?positive|noisy|noise|flapping|fake\s+alert", m):
        return "recurrence", await _recurrence(msg, hosts, mode="noise")
    if re.search(r"recurring|repeat|again\s+and\s+again|baar\s+baar|frequent|permanent\s+fix", m):
        return "recurrence", await _recurrence(msg, hosts, mode="recurring")

    # ---- same root cause grouping ----
    if re.search(r"same\s+root\s+cause|related\s+to\s+(the\s+)?same|common\s+cause|alerts?\s+(are\s+)?related", m):
        return "alert_grouping", await _group_alerts(hostgroup)

    # ---- generic RCA ----
    if re.search(r"(unavailable|went\s+down|became\s+unavailable|is\s+down|not\s+reachable|unreachable|down\s+ho)", m) \
            and re.search(r"(root\s+cause|why|investigate|reason|kyun|kyu|cause)", m):
        return "rca_down_hosts", await _rca_down(hostgroup, hosts)
    if re.search(r"\bcpu\b", m) and re.search(r"(reason|why|cause|kyun|kyu|investigate)", m):
        return "rca_cpu", await _rca_metric(hostgroup, hosts, "cpu")
    if re.search(r"disk", m) and re.search(r"(increas|grow|growing|filling|badh|rising)", m):
        return "rca_disk", await _rca_metric(hostgroup, hosts, "disk")
    if re.search(r"\b(slow|slowly|sluggish|dheema|dheere|lag)\b|affect\w*\s+(application|app)\s+performance|"
                 r"server,?\s+network,?\s+or\s+(the\s+)?application|related\s+to\s+the\s+(server|network|application)", m):
        return "rca_slowness", await _rca_slowness(hostgroup, hosts, by_name)

    # ---- L1 steps / preventive ----
    if re.search(r"troubleshoot|\bl1\b|steps\s+should|what\s+should\s+(our|my|the)\s+(engineer|team)", m):
        return "troubleshooting", await _l1_steps(hostgroup)
    if re.search(r"preventive|prevent|recommend|best\s+next\s+steps", m):
        return "recommendations", await _preventive(hostgroup, hosts)
    return None


async def _alert_ranking(msg, hostgroup, hosts):
    problems = await zabbix.get_active_problems(hostgroup)
    since = int(time.time()) - 7 * 86400
    try:
        events = await zabbix._call("event.get", {"output": ["eventid"], "source": 0, "object": 0, "value": 1,
                                                  "hostids": [h["hostid"] for h in hosts], "time_from": since,
                                                  "selectHosts": ["name"], "limit": 20000})
    except Exception:
        events = []
    servers_only = bool(re.search(r"\bservers?\b", msg, re.I))
    is_server = {h["name"]: categorize_device_type([g["name"] for g in h.get("hostgroups", [])]) == "Servers" for h in hosts}
    now_c, wk_c = {}, {}
    for p in problems:
        n = (p.get("hosts") or [{}])[0].get("name", "?"); now_c[n] = now_c.get(n, 0) + 1
    for e in events:
        n = (e.get("hosts") or [{}])[0].get("name", "?"); wk_c[n] = wk_c.get(n, 0) + 1
    names = set(now_c) | set(wk_c)
    if servers_only and any(is_server.get(n) for n in names):
        names = {n for n in names if is_server.get(n)}
    else:
        servers_only = False
    rank = sorted(names, key=lambda n: (-wk_c.get(n, 0), -now_c.get(n, 0)))[:10]
    what = "servers" if servers_only else "devices"
    rows = [f"{what.capitalize()} with the most alerts, last 7 days (confirmed from monitoring):"]
    rows += [f"{i}. {n}: {wk_c.get(n, 0)} alerts in 7 days, {now_c.get(n, 0)} open now" for i, n in enumerate(rank, 1)]
    if rank:
        rows.append(f"\nAnswer: {rank[0]} generated the most alerts ({wk_c.get(rank[0], 0)} in 7 days).")
    return "\n".join(rows)


async def _event_stats(hosts, days):
    since = int(time.time()) - days * 86400
    ev = await zabbix._call("event.get", {"output": ["eventid", "name", "clock", "r_eventid", "severity"], "source": 0,
                                          "object": 0, "value": 1, "hostids": [h["hostid"] for h in hosts],
                                          "time_from": since, "selectHosts": ["name"], "limit": 20000})
    rids = [e["r_eventid"] for e in ev if e.get("r_eventid", "0") != "0"]
    rclock = {}
    for i in range(0, len(rids), 2000):
        for r in await zabbix._call("event.get", {"output": ["eventid", "clock"], "eventids": rids[i:i + 2000]}):
            rclock[r["eventid"]] = int(r["clock"])
    stats = {}
    for e in ev:
        k = ((e.get("hosts") or [{}])[0].get("name", "?"), e.get("name", "?"))
        d = stats.setdefault(k, {"n": 0, "dur": [], "open": 0, "sev": int(e.get("severity", 0))})
        d["n"] += 1
        if e.get("r_eventid", "0") in rclock:
            d["dur"].append(rclock[e["r_eventid"]] - int(e["clock"]))
        else:
            d["open"] += 1
    return stats


def _fmt_secs(sec: float) -> str:
    sec = int(sec)
    if sec < 3600:
        return f"{max(1, sec // 60)} min"
    if sec < 86400:
        return f"{sec // 3600} h {sec % 3600 // 60} min"
    return f"{sec // 86400} d {sec % 86400 // 3600} h"


async def _recurrence(msg, hosts, mode):
    days = 30 if re.search(r"month|30\s*days|mahine", msg, re.I) else 7
    try:
        stats = await _event_stats(hosts, days)
    except Exception:
        return "Error: monitoring system did not respond."
    def med(x):
        x = sorted(x); return x[len(x) // 2] if x else None
    if mode == "noise":
        cand = [(k, d) for k, d in stats.items() if d["n"] >= 5 and d["dur"] and med(d["dur"]) <= 600]
        cand.sort(key=lambda x: -x[1]["n"])
        rows = [f"Possible false-positive / noisy alerts, last {days} days (CANDIDATES -- need review, not confirmed):",
                "Rule used: fired 5+ times and usually cleared by itself within 10 minutes (flapping)."]
        rows += [f"- {h}: {t} -- {d['n']}x, typically lasts {_fmt_secs(med(d['dur']))}" for (h, t), d in cand[:12]] or ["- none found"]
        info = sum(d["n"] for (h, t), d in stats.items() if d["sev"] <= 1)
        rows.append(f"\nAlso: {info} information-level events (e.g. port speed changes) -- usually not actionable.")
        rows.append("Recommendation: review the thresholds / add a longer delay for the alerts above instead of disabling them.")
        return "\n".join(rows)
    rec = [(k, d) for k, d in stats.items() if d["n"] >= 3]
    rec.sort(key=lambda x: (-x[1]["n"], -x[1]["sev"]))
    rows = [f"Recurring alerts, last {days} days (confirmed from monitoring history): {len(rec)} alert types repeated 3+ times"]
    for (h, t), d in rec[:12]:
        md = med(d["dur"])
        rows.append(f"- {h}: {t} -- {d['n']}x" + (f", typically lasts {_fmt_secs(md)}" if md else "")
                    + (", open now" if d["open"] else ""))
    if re.search(r"permanent|fix", msg, re.I) and rec:
        rows.append("\nNeed a permanent fix (suggested, based on the repeat counts above):")
        for (h, t), d in rec[:5]:
            step = next((txt for rx, txt in _L1_STEPS if re.search(rx, t, re.I)), "Investigate why it keeps returning.")
            rows.append(f"- {h} / {t}: {step}")
    return "\n".join(rows)


async def _group_alerts(hostgroup):
    problems = await zabbix.get_active_problems(hostgroup)
    by_host = {}
    for p in problems:
        by_host.setdefault((p.get("hosts") or [{}])[0].get("name", "?"), []).append(p)
    rows = ["Alerts that probably share a root cause (PROBABLE -- based on host and timing, not confirmed):"]
    n = 0
    for h, ps in sorted(by_host.items(), key=lambda x: -len(x[1])):
        if len(ps) < 3:
            continue
        down = [p for p in ps if re.search(r"unavailable|unreachable|not reachable|no snmp", p.get("name", ""), re.I)]
        kinds = sorted({re.sub(r"\s+", " ", re.sub(r"FS \[.*?\]:?|Camera \[.*?\]|HDD \[.*?\]|\[.*?\]|\(.*?\)|Interface \S+", "", p.get("name", ""))).strip(" :") for p in ps})
        if down:
            rows.append(f"- {h}: {len(ps)} alerts -- '{down[0]['name']}' is probably the cause; the others follow from it.")
        elif all(re.search(r"link down|lower speed", p.get("name", ""), re.I) for p in ps):
            rows.append(f"- {h}: {len(ps)} port alerts -- one switch; probably unused ports or one cabling/patching change.")
        elif all(re.search(r"memory|FS \[|space", p.get("name", ""), re.I) for p in ps):
            rows.append(f"- {h}: {len(ps)} alerts at different thresholds of the same resource(s) ({', '.join(kinds[:3])}) -- one issue, several alert levels.")
        else:
            rows.append(f"- {h}: {len(ps)} alerts on the same device ({', '.join(kinds[:3])}).")
        n += 1
        if n >= 10:
            break
    groups = {}
    for p in problems:
        key = re.sub(r"\[.*?\]", "[]", p.get("name", ""))
        groups.setdefault(key, []).append(p)
    for key, ps in groups.items():
        if len(ps) < 3 or not re.search(r"unreachable|not reachable|unavailable", key, re.I):
            continue
        ps.sort(key=lambda p: int(p["clock"]))
        for i in range(len(ps) - 2):
            if int(ps[i + 2]["clock"]) - int(ps[i]["clock"]) <= 900:
                win = [p for p in ps if 0 <= int(p["clock"]) - int(ps[i]["clock"]) <= 900]
                rows.append(f"- {len(win)} devices became unreachable within 15 minutes of each other "
                            f"({', '.join((p.get('hosts') or [{}])[0].get('name', '?') for p in win[:6])}) -- "
                            "possible shared network/ISP/power cause at that time.")
                break
    if len(rows) == 1:
        rows.append("- No group of related alerts found.")
    return "\n".join(rows)


async def _rca_down(hostgroup, hosts):
    down = [h for h in hosts if host_status(h) == "down"]
    try:
        nvr = [r for r in await get_nvr_status(hostgroup) if r["state"] != "ok"]
    except Exception:
        nvr = []
    problems = await zabbix.get_active_problems(hostgroup)
    rows = [f"Unavailable devices right now and possible root cause ({datetime.now().strftime('%d-%b %H:%M')}):"]
    if not down and not nvr:
        rows.append("Confirmed: no monitored device is unavailable right now.")
    for h in down[:6]:
        bad = [i for i in h.get("interfaces", []) if i.get("available") == "2"]
        kind = {"1": "Zabbix agent", "2": "SNMP", "3": "IPMI", "4": "JMX"}.get(bad[0].get("type"), "monitoring") if bad else "monitoring"
        err = (bad[0].get("error") or "")[:110] if bad else ""
        own = [p for p in problems if (p.get("hosts") or [{}])[0].get("host") == h.get("host")]
        since = min((int(p["clock"]) for p in own if re.search(r"unavailable|not available|unreachable", p.get("name", ""), re.I)), default=None)
        rows.append(f"\n{h['name']}:")
        rows.append(f"  Confirmed: {kind} not responding" + (f" ({err})" if err else "")
                    + ("; no ping reply" if h.get("_icmpping") == "0" else "; ping OK" if h.get("_icmpping") == "1" else "")
                    + (f"; unavailable for {_fmt_age(str(since))}" if since else ""))
        if h.get("_icmpping") == "1" and kind == "Zabbix agent":
            rows.append("  Probable: the server is up (answers ping) but the monitoring agent/service or port 10050 is blocked or stopped.")
        elif h.get("_icmpping") == "0":
            rows.append("  Probable: the device is powered off, hung, or its network path (switch port / link) is down.")
        if h.get("_icmpping") not in ("0", "1") and kind == "Zabbix agent":
            rows.append("  Probable: the agent service stopped, port 10050 blocked by a firewall, or the server is off "
                        "(ping is not monitored for this host, so these cannot be told apart from here).")
        rows += await _rca_lines([h], 30, "unavailable|unreachable|not reachable|agent", 1, strict=True)
    if nvr:
        rows.append(f"\nCCTV: {len(nvr)} NVRs not reachable over their web service "
                    f"({', '.join(r['name'] for r in nvr[:8])}{'...' if len(nvr) > 8 else ''}).")
        rows.append("  Probable: site internet link or the NVR itself; past cases at these sites were mostly network/link issues.")
    rows.append("\nAssumptions are marked 'Probable'. Confirm on site before acting.")
    return "\n".join(rows)


async def _rca_metric(hostgroup, hosts, kind):
    now = await _now_metrics(hostgroup)
    rows = []
    byname = {h["name"]: h for h in hosts}
    if kind == "cpu":
        top = sorted(((n, v["cpu"]) for n, v in now.items() if v.get("cpu") is not None), key=lambda x: -x[1])[:3]
        if not top:
            return "No CPU data is available for your servers."
        hi = [t for t in top if t[1] >= 80]
        rows.append("Confirmed (live): " + (", ".join(f"{n} {v:.0f}%" for n, v in hi) + " above 80% CPU now."
                                            if hi else f"no server is above 80% CPU right now (highest: {top[0][0]} {top[0][1]:.0f}%)."))
        for n, _ in (hi or top[:1]):
            rows.append(f"\n{n}:")
            rows += await _rca_lines([byname[n]], 30, "cpu|processor|load", 2)
        rows.append("\nTypical causes (ASSUMPTIONS until checked on the server): a scheduled job/backup, antivirus scan, "
                    "a stuck or runaway process, or more users/load than usual. Check the top processes at the time of the spike.")
        return "\n".join(rows)
    end = int(time.time())
    raw = await vm.query_range(DISK_ALL_QUERY.replace("$host", ".*"), end - 7 * 86400, end, "1h")
    by_tech = {h["host"]: h["name"] for h in hosts}
    grow = []
    for sr in raw:
        tech = sr.get("metric", {}).get("host", "")
        metric = sr.get("metric", {}).get("__name__", "")
        if tech not in by_tech or "_etc_" in metric:
            continue
        vals = [float(v) for _, v in sr.get("values", []) if v not in (None, "NaN")]
        if len(vals) >= 2:
            grow.append((f"{by_tech[tech]} {_drive_name(metric)}", vals[0], vals[-1]))
    grow.sort(key=lambda x: -(x[2] - x[1]))
    rows.append("Disk growth, last 7 days (confirmed from monitoring):")
    up = [g for g in grow if g[2] - g[1] >= 0.5]
    rows += [f"- {n}: {a:.0f}% -> {b:.0f}% (+{b - a:.1f} pts)" for n, a, b in up[:10]] or ["- No drive grew by more than 0.5 points in 7 days."]
    rows.append("\nWhy (ASSUMPTIONS -- the monitoring sees % used, not which files): database growth, backup files kept on "
                "the same server, log files not rotated, or temp/upload folders. Check the largest folders on the drives above.")
    return "\n".join(rows)


async def _rca_slowness(hostgroup, hosts, by_name):
    now = await _now_metrics(hostgroup)
    problems = await zabbix.get_active_problems(hostgroup)
    rows = ["Application slowness -- what monitoring can confirm (application response time itself is NOT monitored):", ""]
    srv = [(n, v) for n, v in now.items() if (v.get("cpu") or 0) >= 85 or (v.get("mem") or 0) >= 90
           or max(v.get("disk", {}).values() or [0]) >= 95]
    rows.append("Server resources (confirmed, live):")
    for n, v in sorted(srv, key=lambda x: -(x[1].get("mem") or 0))[:8]:
        rows.append(f"- {n}: CPU {v.get('cpu', 0):.0f}%, memory {v.get('mem', 0):.0f}%"
                    + "".join(f", disk {d} {x:.0f}%" for d, x in sorted(v.get("disk", {}).items()) if x >= 95))
    if not srv:
        rows.append("- No server is short of CPU (<85%), memory (<90%) or disk (<95%)." if now else
                    "- No server performance data in your account (not checked).")
    net = []
    if "internet_links" in by_name:
        try:
            for w in await zabbix.get_wan_links():
                if str(w.get("status", "")).lower() != "up" or (w.get("latency_ms") or 0) > 100 or (w.get("packet_loss_pct") or 0) > 5:
                    net.append(f"{w.get('link_name')}: {w.get('status')}, latency {w.get('latency_ms')} ms, loss {w.get('packet_loss_pct')}%")
        except Exception:
            pass
    down = [h["name"] for h in hosts if host_status(h) == "down"]
    rows.append("\nNetwork (confirmed, live):")
    if "internet_links" not in by_name:
        rows.append("- Internet links: not monitored for your account (not checked).")
    else:
        rows += [f"- {x}" for x in net] or ["- Internet links: no outage, high latency (>100 ms) or loss (>5%)."]
    if down:
        rows.append(f"- Devices not responding: {', '.join(down[:8])}")
    rows.append("\nAssessment (PROBABLE):")
    if srv:
        rows.append(f"- Most likely server-side: {', '.join(n for n, _ in srv[:4])} are short of resources. "
                    "If the slow application runs on one of these, that is the probable cause.")
    if net:
        rows.append("- Network issues above may cause slowness for users at the affected site.")
    if not srv and not net and now and "internet_links" in by_name:
        rows.append("- No server or network cause visible -- the cause is probably inside the application/database "
                    "(ASSUMPTION; not monitored here).")
    if not now or "internet_links" not in by_name:
        rows.append("- Not enough server/network data in your account to judge the cause.")
    rows.append("Tell me the server the application runs on (e.g. 'DB02 ka status') for a focused check.")
    return "\n".join(rows)


async def _l1_steps(hostgroup):
    problems = await zabbix.get_active_problems(hostgroup)
    problems.sort(key=lambda p: (-int(p.get("severity", 0)), -int(p.get("clock", 0))))
    rows = ["L1 checklist for the current top issues (STANDARD STEPS -- guidance, not taken from evidence):"]
    seen = set()
    for p in problems:
        if int(p.get("severity", 0)) < 4:
            break
        step = next(((rx, txt) for rx, txt in _L1_STEPS if re.search(rx, p.get("name", ""), re.I)), None)
        host = (p.get("hosts") or [{}])[0].get("name", "?")
        if not step or (step[0], host) in seen:
            continue
        seen.add((step[0], host))
        rows.append(f"\n{host} -- {p.get('name')} [{_SEV_TXT[int(p.get('severity', 0))]}]\n  {step[1]}")
        if len(seen) >= 6:
            break
    rows.append("\nEscalate to L2 if a Disaster alert is not fixed within 30 minutes, or immediately if data loss or "
                "a business-wide outage is possible. Update the helpdesk ticket with what was checked.")
    return "\n".join(rows)


async def _preventive(hostgroup, hosts):
    problems = await zabbix.get_active_problems(hostgroup)
    try:
        stats = await _event_stats(hosts, 30)
    except Exception:
        stats = {}
    disk = sorted({(p.get("hosts") or [{}])[0].get("name") for p in problems if re.search(r"FS \[|space", p.get("name", ""), re.I) and int(p.get("severity", 0)) >= 4})
    mem = sorted({(p.get("hosts") or [{}])[0].get("name") for p in problems if re.search(r"memory", p.get("name", ""), re.I) and int(p.get("severity", 0)) >= 4})
    flap = sorted(((k, d) for k, d in stats.items() if d["n"] >= 20), key=lambda x: -x[1]["n"])[:5]
    old = [p for p in problems if int(p.get("severity", 0)) >= 4 and time.time() - int(p["clock"]) > 30 * 86400]
    rows = ["Recommended preventive actions (RECOMMENDATIONS based on current monitoring data):"]
    if disk:
        rows.append(f"1. Disk capacity: {len(disk)} servers have drives above 90% ({', '.join(disk)}). "
                    "Clean up / archive backups and extend volumes before they fill.")
    if mem:
        rows.append(f"2. Memory: {', '.join(mem)} run above 85% memory. Review the applications and plan RAM upgrades.")
    if flap:
        rows.append("3. Repeating alerts (30 days): " + "; ".join(f"{h} '{t}' {d['n']}x" for (h, t), d in flap)
                    + ". Find the permanent cause or tune the thresholds.")
    if old:
        rows.append(f"4. {len(old)} high/critical alerts have been open for more than 30 days -- fix them or accept them formally.")
    rows.append("5. Keep tickets assigned: unassigned critical tickets delay fixes.")
    return "\n".join(rows)


# ---------------- full host report ("give me DB01", "DB01 ke saare metrics") ----------------
_HOST_REPORT_RE = re.compile(
    r"\b(give\s+me|show(\s+me)?|all\s+(the\s+)?metrics|metrics|full\s+details?|details?|report|overview|"
    r"everything|all\s+info|summary|healthy|health|sab\s*kuch|saare|sare|sabhi|poora|pura|batao|dikhao|bata\s+do)\b", re.I)
_HOST_ITEM_RE = re.compile(
    r"uptime|processes|threads|swap|load|queue|services?\b|response\s+time|ping|loss|temperature|battery|fan|power|"
    r"voltage|output|input|sessions?|connections?|licen[cs]e|vpn|volume|smart|capacity|utili[sz]ation|memory|cpu|disk|"
    r"space|free|used|clients?|users?|version|serial|model|firmware", re.I)
_HOST_ITEM_SKIP_RE = re.compile(r"walk|discovery|table|lld|interface|ifc|\bport\b|bits|packets|errors|discarded|"
                                r"operational status|speed|duplex|type of|^\d+ \S+:|queue|rate\b|waiting|page faults|"
                                r"dpc|interrupt|privileged|user time|idle time|context switch|in units|\(units\)|"
                                r"capacity$|: capacity|total$|ICMP ping$", re.I)


def _report_hosts(msg: str, hosts: list[dict]) -> list[dict]:
    generic = (_NVR_QUERY_GENERIC | _HOST_GENERIC | _CAT_WORDS | {
        "give", "show", "metrics", "metric", "details", "detail", "report", "overview", "everything", "info",
        "summary", "healthy", "health", "saare", "sare", "sabhi", "poora", "pura", "dikhao", "batao", "all", "the",
        "server", "servers", "full", "related", "of", "for", "me", "is", "its", "uske", "iske", "about", "data"}) - {
        "firewall", "sophos", "switch", "nas", "qnap", "ups", "ap", "core", "esxi", "cctv", "nvr"}
    toks = [w for w in re.findall(r"[a-z0-9]+", msg.lower()) if w not in generic]
    words = {w for w in toks if len(w) >= 2 or w.isdigit()}
    if not words or not (words - {"firewall", "sophos", "switch", "nas", "qnap", "ups", "ap", "core", "esxi", "cctv", "nvr"}
                         or len(words) >= 2):
        return []
    phrase = "".join(toks)
    whole = [h for h in hosts if phrase and (_nk(h["name"]) == phrase or _nk(h.get("host", "")) == phrase)]
    if whole:
        return whole
    exact = [h for h in hosts if _nk(h["name"]) in {_nk(w) for w in words} or _nk(h.get("host", "")) in {_nk(w) for w in words}]
    if exact:
        return exact
    hits = [h for h in hosts if words & (_words(h["name"]) | _words(h.get("host", "")))]
    # the more question words a host name contains, the better ("firewall 2" -> Firewall 2, not 1)
    if hits:
        best = max(len(words & (_words(h["name"]) | _words(h.get("host", "")))) for h in hits)
        hits = [h for h in hits if len(words & (_words(h["name"]) | _words(h.get("host", "")))) == best]
    return hits


async def _host_report(h: dict, user, by_name: dict) -> str:
    hostgroup = user.tenant.zabbix_hostgroup if user.tenant else ""
    dtype = categorize_device_type([g["name"] for g in h.get("hostgroups", [])])
    ip = next((i.get("ip") for i in h.get("interfaces", []) if i.get("ip")), "-")
    st = host_status(h)
    if dtype == "CCTV / NVR":
        try:
            _r = next((x for x in await get_nvr_status(hostgroup) if x["name"] == h["name"]), None)
            if _r:
                st = "up" if _r["state"] == "ok" else "not reachable"
        except Exception:
            pass
    stamp = datetime.now().strftime("%d-%b-%Y %H:%M IST")
    rows = [f"**{h['name']}** -- full report (live, {stamp})",
            f"Type: {dtype} | IP: {ip} | Status: {st.upper()}"
            + (" | in maintenance" if h.get("maintenance_status") == "1" else "")]
    if st == "down":
        bad = [i for i in h.get("interfaces", []) if i.get("available") == "2"]
        if bad and bad[0].get("error"):
            rows.append(f"Monitoring error: {bad[0]['error'][:160]}")

    # NVR: camera / recording / HDD details
    if dtype == "CCTV / NVR":
        try:
            live = await get_nvr_status(hostgroup)
            r = next((x for x in live if x["name"] == h["name"]), None)
            if r:
                rows += ["", _nvr_detail(r, full=True)]
        except Exception:
            pass

    # 24 h performance (agent hosts, from the metrics database)
    end = int(time.time())
    hf = _promql_exact(h["host"])
    try:
        cpu, mem, disk = await asyncio.gather(
            vm.query_range(settings.VM_QUERY_CPU.replace("$host", hf), end - 86400, end, "15m"),
            vm.query_range(settings.VM_QUERY_MEMORY.replace("$host", hf), end - 86400, end, "15m"),
            vm.query_range(DISK_ALL_QUERY.replace("$host", hf), end - 86400, end, "15m"))
    except Exception:
        cpu = mem = disk = []
    perf = []
    for label, raw in (("CPU", cpu), ("Memory", mem)):
        stt = _series_stats(raw)
        if stt:
            _, avg, peak, last = stt[0]
            perf.append(f"- {label}: now {last:.0f}%, avg {avg:.0f}%, peak {peak:.0f}%")
    for labels, avg, peak, last in sorted(_series_stats(disk), key=lambda x: x[0].get("__name__", "")):
        metric = labels.get("__name__", "")
        if "_etc_" not in metric:
            perf.append(f"- Disk {_drive_name(metric)}: now {last:.0f}% used, peak {peak:.0f}%"
                        + ("  <-- above 90%" if last >= 90 else ""))
    if perf:
        rows += ["", "Performance (last 24 h):"] + perf

    # every other live metric Zabbix has for this device
    try:
        items = await zabbix._call("item.get", {"hostids": [h["hostid"]], "filter": {"status": 0},
                                                "output": ["name", "lastvalue", "units", "lastclock", "value_type"],
                                                "sortfield": "name"})
    except Exception:
        items = []
    fresh = [i for i in items if time.time() - int(i.get("lastclock") or 0) < 3600 and i.get("lastvalue", "") != ""]
    oper = [i for i in fresh if re.search(r"operational status", i["name"], re.I)]
    other = [i for i in fresh if _HOST_ITEM_RE.search(i["name"]) and not _HOST_ITEM_SKIP_RE.search(i["name"])
             and not (perf and re.search(r"^(windows|linux)?:?\s*(cpu utili|memory utili|fs \[|/.*: space)", i["name"], re.I))
             and i.get("value_type") in ("0", "1", "3", "4")]
    vpn = [i for i in other if re.match(r"^VPN .*: status$", i["name"])]
    other = [i for i in other if not i["name"].startswith("VPN ")]
    lic_st = {"0": "none", "1": "evaluating", "2": "not subscribed", "3": "subscribed", "4": "EXPIRED", "5": "deactivated"}
    lic = {}
    for i in [i for i in other if i["name"].startswith("Licence ")]:
        nm, _, field = i["name"][8:].partition(": ")
        lic.setdefault(nm, {})[field] = i.get("lastvalue", "")
    other = [i for i in other if not i["name"].startswith("Licence ")]
    for i in other:
        if re.search(r"agent ping$", i["name"], re.I):
            i["name"], i["lastvalue"], i["units"] = "Zabbix agent", "responding" if i.get("lastvalue") == "1" else "NOT responding", ""
    extra = []
    seen = set()
    for i in other:
        if i["name"].lower().startswith("uptime") and i.get("lastvalue") in ("0", ""):
            continue
        if i.get("units") == "B":
            try:
                i = {**i, "lastvalue": f"{float(i['lastvalue']) / 1073741824:.1f}", "units": "GB"}
            except ValueError:
                pass
        txt = f"{i['name']}: {i['lastvalue']}" if i["name"] == "Zabbix agent" else _fmt_item(i)
        if txt in seen or len(txt) > 140:
            continue
        seen.add(txt)
        extra.append(f"- {txt}")
    for nm, f in sorted(lic.items()):
        stx = lic_st.get(f.get("status", ""), f.get("status", "?"))
        exp = f.get("expiry", "")
        extra.append(f"- Licence {nm}: {stx}" + (f", expires {exp}" if exp and exp != "fail" else ""))
    if vpn:
        off = [i["name"][4:].split(":")[0] for i in vpn if i.get("lastvalue") != "1"]
        extra.append(f"- VPN tunnels: {len(vpn) - len(off)} active, {len(off)} inactive" + (f" ({', '.join(off)})" if off else ""))
    if oper:
        down_p = [re.sub(r"^.*Interface\s+([^(:]+).*$", r"\1", i["name"]).strip() for i in oper if i.get("lastvalue") == "2"]
        up_n = sum(1 for i in oper if i.get("lastvalue") == "1")
        extra.append(f"- Ports: {up_n} up, {len(down_p)} down" + (f" (down: {', '.join(down_p[:25])})" if down_p else ""))
    if extra:
        rows += ["", "Device metrics (latest values):"] + extra[:40]
        if len(extra) > 40:
            rows.append(f"  ... {len(extra) - 40} more")
    if h.get("_icmpping") in ("0", "1"):
        extra.insert(0, "- Ping: " + ("reachable" if h["_icmpping"] == "1" else "NOT reachable"))
    if not perf and not extra and dtype != "CCTV / NVR":
        rows += ["", "No performance metrics are collected for this device (it is checked for availability only)."]

    # alerts and tickets
    try:
        problems = await zabbix.get_active_problems(hostgroup)
    except Exception:
        problems = []
    own = sorted([p for p in problems if any(x.get("host") == h.get("host") for x in p.get("hosts", []))],
                 key=lambda p: (-int(p.get("severity", 0)), -int(p.get("clock", 0))))
    rows += ["", f"Open problems: {len(own)}"]
    rows += [f"- [{_SEV_TXT[int(p.get('severity', 0))]}] {p.get('name')} (open {_fmt_age(p.get('clock'))})" for p in own[:10]]
    if len(own) > 10:
        rows.append(f"  ... {len(own) - 10} more")
    try:
        ev = await zabbix._call("event.get", {"output": ["eventid"], "source": 0, "object": 0, "value": 1,
                                              "hostids": [h["hostid"]], "time_from": end - 7 * 86400, "limit": 5000})
        rows.append(f"Alerts in the last 7 days: {len(ev)}")
    except Exception:
        pass
    if "tickets_overview" in by_name:
        try:
            tks = await glpi.get_tickets(user.tenant.glpi_entity_id if user.tenant else 0, limit=500)
            mine = [t for t in tks if _int(t.get("status"), 1) not in (5, 6)
                    and (m := _ZBX_TITLE_RE.match(t.get("name") or "")) and _nk(m.group(1)) == _nk(h["name"])]
            rows.append(f"Open helpdesk tickets: {len(mine)}" + (": " + ", ".join(_tline(t) for t in mine[:6]) if mine else ""))
        except Exception:
            pass
    return "\n".join(rows)


async def _nvr_ranking(hostgroup: str, msg: str) -> str:
    m = re.search(r"(\d{1,2})\s*(din|days?)", msg, re.I)
    days = int(m.group(1)) if m else (30 if re.search(r"mahine|month", msg, re.I) else 7)
    days = max(1, min(days, 30))
    hosts = await zabbix.get_hosts(hostgroup)
    if not hostgroup:
        hosts = [h for h in hosts if re.search(r"cctv|nvr", h.get("name", ""), re.I)]
    if not hosts:
        return "No NVRs are monitored."
    events = await zabbix._call("event.get", {
        "output": ["eventid", "name", "clock"], "source": 0, "object": 0, "value": 1,
        "hostids": [h["hostid"] for h in hosts], "time_from": int(time.time()) - days * 86400,
        "selectHosts": ["name"], "limit": 5000})
    per: dict[str, list[int]] = {}
    for e in events:
        h = (e.get("hosts") or [{}])[0].get("name", "?")
        d = per.setdefault(h, [0, 0])
        d[1] += 1
        if re.search(r"not reachable|unreachable|unavailable|no data", e.get("name", ""), re.I):
            d[0] += 1
    if not per:
        return f"No NVR problems in the last {days} days."
    rank = sorted(per.items(), key=lambda x: (-x[1][0], -x[1][1]))[:10]
    rows = [f"NVRs with the most problems, last {days} days (live from monitoring):"]
    rows += [f"{i}. {h}: not reachable {d[0]}x, {d[1]} problem(s) in total" for i, (h, d) in enumerate(rank, 1)]
    return "\n".join(rows)


async def _direct_answer(msg: str, user: User, by_name: dict):
    """(tool name, answer) for question shapes the small model got wrong, else None."""
    hostgroup = user.tenant.zabbix_hostgroup if user.tenant else ""
    nvr_only = bool(user.tenant and user.tenant.nvr_only and not user.is_admin)
    if nvr_only and _TICKET_WORD_RE.search(msg):
        return "tickets", ("Helpdesk tickets are not part of your account. You can ask about your CCTV/NVR "
                            "status or history, e.g. \"bikaner nvr status\" or \"nagpur nvr pehle down hua tha?\".")
    if _NVR_DIRECT_RE.search(msg) and _RANKING_RE.search(msg):
        return "nvr_ranking", await _nvr_ranking(hostgroup, msg)
    if (_NVR_DIRECT_RE.search(msg) and _WHY_RE.search(msg) and not _HISTORY_DIRECT_RE.search(msg)
            and "nvr_search" in by_name and "host_rca" in by_name):
        live = await by_name["nvr_search"].ainvoke({"query": msg})
        cand = [w for w in re.findall(r"[a-z0-9_]+", msg.lower())
                if len(w) >= 4 and w not in _NVR_QUERY_GENERIC and not _WHY_RE.search(w)]
        if cand:
            return "host_rca", live + "\n\n" + await by_name["host_rca"].ainvoke({"name": cand[0], "period": "7d"})
        return "nvr_search", live
    if not _WHY_RE.search(msg) and not _HISTORY_DIRECT_RE.search(msg) and not _TICKET_WORD_RE.search(msg) \
            and not _SOP_DIRECT_RE.search(re.sub(r"\bfirewalls?\b", " ", msg, flags=re.I)):
        try:
            _hs = await zabbix.get_hosts(hostgroup)
        except Exception:
            _hs = []
        picked = _report_hosts(msg, _hs)
        rest = {w for w in _words(msg) if not any(w in _words(h['name']) | _words(h.get('host', '')) for h in picked)}
        bare = picked and not (rest - {'give', 'me', 'show', 'the', 'of', 'for', 'about', 'ka', 'ki', 'ke', 'is', 'host'})
        if picked and len(picked) <= 3 and (_HOST_REPORT_RE.search(msg) or bare):
            parts = [await _host_report(h, user, by_name) for h in picked]
            return "host_report", "\n\n---\n\n".join(parts)
    if not _NVR_DIRECT_RE.search(msg):
        ops = await _ops_answer(msg, user, by_name)
        if ops:
            return ops
    if "tickets_overview" in by_name:
        g = await _glpi_answer(msg, user)
        if g:
            return "tickets", g
    if not _NVR_DIRECT_RE.search(msg) and not any(c[1].search(msg) for c in _DEVICE_CATS if c[0] != "Servers"):
        try:
            _hosts = await zabbix.get_hosts(hostgroup)
        except Exception:
            _hosts = []
        named = _tenant_host_named(msg, _hosts)
        if not named and _HEALTH_RE.search(msg) and not _SOP_DIRECT_RE.search(msg):
            return "health_summary", await _health_summary(msg, user, by_name)
        if (not named and _METRIC_WORD_RE.search(msg) and not _HISTORY_DIRECT_RE.search(msg)
                and not _SOP_DIRECT_RE.search(msg)
                and (not _PROBLEMS_DIRECT_RE.search(msg)
                     or re.search(r"\b(next|agle|forecast|predict|run\s+out)\b", msg, re.I))
                and not _WHY_RE.search(msg)):
            return "fleet_metrics", await _fleet_metrics(msg, hostgroup)
    if (not _WHY_RE.search(msg) and not _HISTORY_DIRECT_RE.search(msg)
            and not _SOP_DIRECT_RE.search(re.sub(r"\bfirewalls?\b", " ", msg, flags=re.I))):
        dev = await _device_answer(msg, hostgroup)
        if dev:
            return "device_status", dev
    if _WHY_RE.search(msg) and not _HISTORY_DIRECT_RE.search(msg) and "host_rca" in by_name:
        try:
            hosts = await zabbix.get_hosts(hostgroup)
        except Exception:
            hosts = []
        for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,}", msg):
            lw = w.lower()
            if lw in _NVR_QUERY_GENERIC or lw in _HOST_GENERIC or _WHY_RE.search(lw) or len(_norm(w)) < 3:
                continue
            if any(_norm(w) in _norm(h.get("name")) or _norm(w) in _norm(h.get("host")) for h in hosts):
                return "host_rca", await by_name["host_rca"].ainvoke({"name": w, "period": "30d"})
    if (_PROBLEMS_DIRECT_RE.search(msg) and not _NVR_DIRECT_RE.search(msg) and not _WHY_RE.search(msg)
            and not _HISTORY_DIRECT_RE.search(msg) and "list_open_problems" in by_name):
        n = re.search(r"\b(top|first|pehle)\s+(\d{1,2}|three|five|ten|teen|paanch)\b", msg, re.I)
        lim = 10
        if n:
            w = n.group(2).lower()
            lim = {"three": 3, "teen": 3, "five": 5, "paanch": 5, "ten": 10}.get(w) or int(w)
        sev = "High" if re.search(r"\b(critical|urgent|immediate|serious)\b", msg, re.I) else "Information"
        return "list_open_problems", await by_name["list_open_problems"].ainvoke({"min_severity": sev, "limit": lim})
    return None


def _ticket_host(title: str) -> str:
    # The Zabbix->GLPI integration titles tickets "[Zabbix] <host name> (<ip>): <alert>"
    m = re.match(r"\[Zabbix\]\s*(.+?)\s+\(", title or "")
    return m.group(1) if m else ""


def _cam(c: dict) -> str:
    return f"ch {c['channel']} {c['name']}"


def _cam_state(c: dict) -> str:
    online = "online" if c["online"] else "offline" if c["online"] is False else "no data"
    rec = "recording" if c["recording"] else "not recording" if c["recording"] is False else "no data"
    return f"{_cam(c)}: {online}, {rec}"


def _nvr_problems(r: dict) -> tuple[list, list, list, list]:
    """(offline cameras, not-recording cameras, faulty HDD states, no-data
    cameras) of one live NVR row. No data = the channel dropped out of the
    NVR's channel list (its items went unsupported), so its state is unknown."""
    return ([c for c in r["cameras"] if c["online"] is False],
            [c for c in r["cameras"] if c["recording"] is False],
            [x for x in r["hdd"] if x.lower() not in NVR_HDD_OK],
            [c for c in r["cameras"] if c["online"] is None])


def _nvr_counts(r: dict) -> str:
    # From the camera list, not channels_total: that one leaves out no-data cameras
    cams = r["cameras"]
    nodata = sum(1 for c in cams if c["online"] is None)
    return (f"cameras online {sum(1 for c in cams if c['online'])}/{len(cams)}, "
            f"recording {sum(1 for c in cams if c['recording'])}/{len(cams)}"
            + (f", {nodata} no data" if nodata else ""))


def _nvr_uptime(r: dict) -> str:
    sec = r["uptime_seconds"]
    return f"{sec // 86400}d {(sec % 86400) // 3600}h" if sec is not None else "unknown"


def _nvr_hdd(r: dict) -> str:
    return ", ".join("OK" if x == "ok" else x for x in r["hdd"]) or "no data"


def _nvr_detail(r: dict, full: bool, cam_words: set[str] = frozenset()) -> str:
    if r["state"] != "ok":
        return f"{r['name']}: NO DATA, monitoring cannot reach this NVR ({NVR_STATE.get(r['state'], r['state'])})."
    off, norec, bad_hdd, nodata = _nvr_problems(r)
    lines = [f"{r['name']}: {'NEEDS ATTENTION' if off or norec or bad_hdd or nodata else 'HEALTHY'}",
             f"  uptime {_nvr_uptime(r)}, {_nvr_counts(r)}, HDD {_nvr_hdd(r)}",
             "  offline cameras: " + (", ".join(map(_cam, off)) or "none"),
             "  not recording: " + (", ".join(map(_cam, norec)) or "none")]
    if nodata:
        lines.append("  status unknown, no data (missing from the NVR's channel list): " + ", ".join(map(_cam, nodata)))
    # Minus the NVR's own name words: "ahmedabad" is in every AHMEDABAD_* camera name
    named = [c for c in r["cameras"] if (cam_words - _words(r["name"])) & _words(c["name"])]
    if named:
        lines.append("  asked-about cameras: " + "; ".join(map(_cam_state, named)))
    elif full and r["cameras"]:
        # One NVR asked about: name every camera, for "is the lobby camera working"
        lines.append("  all cameras: " + ", ".join(map(_cam, r["cameras"][:40])))
    return "\n".join(lines)


def _nvr_fleet(rows: list[dict], topic: str, skip_nodata: bool = False) -> str:
    """Live version of one rag_indexer fleet document (fleet-<topic>).
    skip_nodata: the no-data camera line is already in this answer."""
    ok = [r for r in rows if r["state"] == "ok"]
    if topic in ("offline", "recording"):
        idx, word = (0, "offline") if topic == "offline" else (1, "not recording")
        hits = [(r["name"], _nvr_problems(r)[idx]) for r in ok]
        hits = [(n, cams) for n, cams in hits if cams]
        nodata = [(r["name"], _nvr_problems(r)[3]) for r in ok if _nvr_problems(r)[3]]
        out = [f"Cameras {word}: none."] if not hits else \
            [f"Cameras {word}: {sum(len(c) for _, c in hits)} on {len(hits)} NVRs"] + \
            [f"- {n} ({len(c)}): {', '.join(map(_cam, c))}" for n, c in hits]
        if nodata and not skip_nodata:
            out.append(f"Cameras with no data (missing from the NVR's channel list): "
                       + "; ".join(f"{n}: {', '.join(map(_cam, c))}" for n, c in nodata))
        return "\n".join(out)
    if topic == "hdd":
        bad = [f"- {r['name']}: {', '.join(_nvr_problems(r)[2])}" for r in ok if _nvr_problems(r)[2]]
        return "\n".join([f"HDD problems on {len(bad)} NVRs:"] + bad) if bad else f"HDD problems: none (all OK on the {len(ok)} reachable NVRs)."
    if topic == "nodata":
        bad = [f"- {r['name']} ({NVR_STATE.get(r['state'], r['state'])})" for r in rows if r["state"] != "ok"]
        return "\n".join([f"NVRs not reachable (no data): {len(bad)}"] + bad) if bad else "NVRs not reachable: none."
    attention = [r["name"] for r in ok if any(_nvr_problems(r))]
    return (f"Total NVRs: {len(rows)}, healthy: {len(ok) - len(attention)}, need attention: {len(attention)}, "
            f"not reachable: {len(rows) - len(ok)}\n"
            f"Cameras offline: {sum(len(_nvr_problems(r)[0]) for r in ok)}, "
            f"not recording: {sum(len(_nvr_problems(r)[1]) for r in ok)}\n"
            "Need attention: " + (", ".join(attention) or "none"))


def _nvr_overview(rows: list[dict]) -> str:
    """Every NVR: totals, every problem list, then one line per reachable NVR."""
    # Problems first: the small model tends to stop reading a long list
    out = [_nvr_fleet(rows, t, skip_nodata=t == "recording") for t in ("summary", "offline", "recording", "hdd", "nodata")]
    ok = [r for r in rows if r["state"] == "ok"]
    attention = [r for r in ok if any(_nvr_problems(r))]
    if attention:
        out.append("NVRs needing attention (uptime, cameras, HDD):\n" + "\n".join(
            f"- {r['name']}: up {_nvr_uptime(r)}, {_nvr_counts(r)}, HDD {_nvr_hdd(r)}" for r in attention))
    # Healthy ones on one line: a long per-NVR list made the 3B model mix up
    # rows (it once gave Ahmedabad's 0/7 recording as 7/7).
    healthy = [r for r in ok if r not in attention]
    if healthy:
        out.append(f"Healthy NVRs: {len(healthy)} (all cameras online and recording, HDD OK). In the answer give "
                   "only this count unless the user asks for their names or uptime. With uptime: "
                   + ", ".join(f"{r['name']} ({_nvr_uptime(r)})" for r in healthy))
    return "\n\n".join(out)


def _nvr_pick(live: list[dict], query: str) -> list[dict]:
    """NVRs named in the question: exact name word, then a close spelling
    ("hyderabad" -> HYDRABAD, "rourkela" -> RAURKELA), plus the HO alias."""
    q = query.lower()
    words = {_NVR_CITY_ALIASES.get(w, w) for w in _words(q) if len(w) >= 3 and w not in _NVR_QUERY_GENERIC}
    picked = [r for r in live if words & _words(r["name"])]
    if not picked and words:
        picked = [r for r in live if any(difflib.SequenceMatcher(None, w, t).ratio() >= 0.8
                                         for w in words if len(w) >= 4
                                         for t in _words(r["name"]) if len(t) >= 4)]
    if _NVR_HO_RE.search(q):
        picked += [r for r in live if "ho" in _words(r["name"]) and r not in picked]
    return picked


def _drive_name(metric_name: str) -> str:
    # zabbix_vfs_fs_dependent_size_c:_pused -> C:, ..._boot_pused -> /boot,
    # ..._pused (no mount part: Linux root) -> /
    mid = metric_name[len("zabbix_vfs_fs_dependent_size_"):-len("pused")].strip("_")
    if not mid:
        return "/"
    return mid.upper() if mid.endswith(":") else "/" + mid.replace("_", "/")


def _build_tools(user: User, message: str = "", earlier: str = ""):
    """message: the user's question as typed. nvr_search also matches NVR names
    in it: the small model sometimes drops the name from its tool query
    ("HO cctv ki recording chal rahi hai?" -> query "recording").
    earlier: the user's previous turns, for follow-ups ("uski recording?")."""
    from langchain_core.tools import tool

    hostgroup = user.tenant.zabbix_hostgroup if user.tenant else ""
    _said = _words(f"{message} {earlier}")

    def _user_host(name: str) -> str:
        if not message or (_words(name) & _said):
            return name
        typed = [w for w in re.findall(r"[a-z0-9][a-z0-9_.-]*", message.lower())
                 if len(w) >= 4 and w not in _NVR_QUERY_GENERIC and w not in _HOST_GENERIC]
        return typed[0] if typed else name
    entity_id = user.tenant.glpi_entity_id if user.tenant else 0

    @tool(return_direct=True)
    async def list_open_problems(min_severity: Literal["Information", "Warning", "Average", "High", "Disaster"] = "Information",
                                 limit: int = 10) -> str:
        """List the currently open (unresolved) problems, most severe first.
        min_severity filters out anything below that level. limit is the max rows (1-25)."""
        try:
            problems = await zabbix.get_active_problems(hostgroup)
        except Exception:
            return "Error: monitoring system did not respond."
        floor = SEVERITY.index(min_severity)
        problems = [p for p in problems if int(p.get("severity", 0)) >= floor]
        if not problems:
            return "No open problems."
        problems.sort(key=lambda p: (-int(p.get("severity", 0)), -int(p.get("clock", 0))))
        limit = max(1, min(int(limit), 25))
        rows = [f"Total open problems: {len(problems)}" + (f" (showing {limit})" if len(problems) > limit else "")]
        for p in problems[:limit]:
            host = p["hosts"][0]["name"] if p.get("hosts") else "Unknown"
            rows.append(f"- [{SEVERITY[int(p.get('severity', 0))]}] {host}: {p.get('name', '?')} "
                        f"(open for {_fmt_age(p.get('clock'))})")
        return "\n".join(rows)

    @tool(return_direct=True)
    async def check_host(name: str) -> str:
        """Get the status (up/down), IP, device type and open problems of a host.
        name can be part of the host name, e.g. "PATNA" or "DB01"."""
        try:
            hosts = await zabbix.get_hosts(hostgroup)
        except Exception:
            return "Error: monitoring system did not respond."
        matches, note = _resolve_hosts(hosts, _user_host(name))
        if not matches:
            return note
        try:
            problems = await zabbix.get_active_problems(hostgroup)
        except Exception:
            problems = []
        out = [note.rstrip()] if note else []
        if len(matches) > 5:
            out.append(f"{len(matches)} hosts match; showing 5. Ask with a more specific name.")
        for h in matches[:5]:
            ip = next((i.get("ip") for i in h.get("interfaces", []) if i.get("ip")), "-")
            dtype = categorize_device_type([g["name"] for g in h.get("hostgroups", [])])
            maint = ", in maintenance" if h.get("maintenance_status") == "1" else ""
            own = [p for p in problems if any(x.get("host") == h.get("host") for x in p.get("hosts", []))]
            line = f"{h['name']}: {host_status(h)}{maint}, IP {ip}, type {dtype}, open problems: {len(own)}"
            for p in own[:5]:
                line += f"\n  - [{SEVERITY[int(p.get('severity', 0))]}] {p.get('name', '?')} (open for {_fmt_age(p.get('clock'))})"
            out.append(line)
        return "\n".join(out)

    @tool(return_direct=True)
    async def hosts_overview() -> str:
        """Count of all monitored hosts by device type and status (up/down/unknown),
        plus the names of hosts that are down."""
        try:
            hosts = await zabbix.get_hosts(hostgroup)
        except Exception:
            return "Error: monitoring system did not respond."
        if not hosts:
            return "No monitored hosts."
        by_type: dict[str, dict[str, int]] = {}
        down = []
        for h in hosts:
            dtype = categorize_device_type([g["name"] for g in h.get("hostgroups", [])])
            st = host_status(h)
            by_type.setdefault(dtype, {"up": 0, "down": 0, "unknown": 0})[st] += 1
            if st == "down":
                down.append(h["name"])
        rows = [f"Total hosts: {len(hosts)}, down: {len(down)}"]
        for dtype, c in sorted(by_type.items()):
            rows.append(f"- {dtype}: {c['up']} up, {c['down']} down, {c['unknown']} unknown")
        if down:
            shown = f" (first 20 of {len(down)})" if len(down) > 20 else ""
            rows.append(f"Down hosts{shown}: " + ", ".join(sorted(down)[:20]))
        return "\n".join(rows)

    async def _host_metrics(name: str, period: str = "24h") -> str:
        try:
            hosts = await zabbix.get_hosts(hostgroup)
        except Exception:
            return "Error: monitoring system did not respond."
        matches, note = _resolve_hosts(hosts, _user_host(name))
        if not matches:
            return note
        back, step = METRIC_PERIODS[period]
        end = int(time.time())
        out = [note.rstrip()] if note else []
        if len(matches) > 3:
            out.append(f"{len(matches)} hosts match; showing 3. Ask with a more specific name.")
        for h in matches[:3]:
            hf = _promql_exact(h["host"])
            try:
                cpu, mem, disk = await asyncio.gather(
                    vm.query_range(settings.VM_QUERY_CPU.replace("$host", hf), end - back, end, step),
                    vm.query_range(settings.VM_QUERY_MEMORY.replace("$host", hf), end - back, end, step),
                    vm.query_range(DISK_ALL_QUERY.replace("$host", hf), end - back, end, step),
                )
            except Exception:
                return "Error: metrics database did not respond."
            lines = [f"{h['name']} (last {period}):"]
            for label, raw in (("CPU", cpu), ("Memory", mem)):
                stats = _series_stats(raw)
                if stats:
                    _, avg, peak, last = stats[0]
                    lines.append(f"  {label}: avg {avg:.0f}%, peak {peak:.0f}%, now {last:.0f}%")
            for labels, avg, peak, last in sorted(_series_stats(disk), key=lambda s: s[0].get("__name__", "")):
                metric = labels.get("__name__", "")
                if "_etc_" in metric:
                    continue
                lines.append(f"  Disk {_drive_name(metric)}: now {last:.0f}% used (peak {peak:.0f}%)")
            if len(lines) == 1:
                lines.append("  No CPU/memory/disk data (not a server with an agent, e.g. a switch or camera).")
            out.append("\n".join(lines))
        return "\n".join(out)

    # The 3B model calls one tool for "X utilization, and any tickets on X?":
    # each of these two also answers the other half when the typed question asks it.
    asks_usage, asks_tickets = bool(_ASKS_USAGE_RE.search(message)), bool(_ASKS_TICKETS_RE.search(message))
    has_glpi = not (user.tenant and user.tenant.nvr_only and not user.is_admin)

    @tool(return_direct=True)
    async def host_metrics(name: str, period: Literal["1h", "6h", "24h", "7d", "30d"] = "24h") -> str:
        """CPU %, memory % and disk % used (average, peak, latest) of a server over a past
        period: its utilization, usage, load or performance. Use for "X utilization",
        "how was the CPU last night", "is the disk filling up", etc.
        name can be part of the host name."""
        out = await _host_metrics(name, period)
        if asks_tickets and has_glpi:
            out += "\n\n" + await _host_tickets(name)
        return out

    @tool(return_direct=True)
    async def tickets_overview() -> str:
        """Helpdesk (GLPI) tickets: how many are open, pending, resolved, overdue, and the
        newest open tickets."""
        try:
            counts = await glpi.get_ticket_breakdown(entity_id)
            recent = await glpi.get_tickets(entity_id, limit=200)
        except Exception:
            return "Error: helpdesk system did not respond."
        rows = [f"Tickets (latest {counts['total']} checked): {counts['open']} open, "
                f"{counts['pending']} pending, {counts['resolved']} resolved, {counts['overdue']} overdue"]
        open_tickets = [t for t in recent if t.get("status") not in (5, 6)][:5]
        if open_tickets:
            rows.append("Newest open tickets:")
        for t in open_tickets:
            rows.append(f"- #{t.get('id')} [{TICKET_PRIORITY.get(t.get('priority'), 'Medium')}, "
                        f"{TICKET_STATUS.get(t.get('status'), '?')}] {t.get('name', 'Untitled')} "
                        f"(opened {str(t.get('date_creation', ''))[:16]})")
        return "\n".join(rows)

    async def _host_tickets(name: str) -> str:
        try:
            hosts = await zabbix.get_hosts(hostgroup)
        except Exception:
            return "Error: monitoring system did not respond."
        matches, note = _resolve_hosts(hosts, _user_host(name))
        if not matches:
            return note
        if len(matches) > 3:
            return (f"{len(matches)} hosts match '{name}': "
                    + ", ".join(h["name"] for h in matches[:10]) + ". Ask with a more specific name.")
        try:
            recent = await glpi.get_tickets(entity_id, limit=HOST_TICKET_SCAN)
        except Exception:
            return "Error: helpdesk system did not respond."
        try:
            problems = await zabbix.get_active_problems(hostgroup)
        except Exception:
            problems = []
        out = [note.rstrip()] if note else []
        for h in matches:
            # "Any issue on X" is answered by its open alerts as much as by tickets
            live = [p for p in problems if any(x.get("host") == h.get("host") for x in p.get("hosts", []))]
            out.append(f"{h['name']} open problems now: {len(live)}" + "".join(
                f"\n- [{SEVERITY[int(p.get('severity', 0))]}] {p.get('name', '?')} (open for {_fmt_age(p.get('clock'))})"
                for p in live[:5]))
            keys = {_norm(h.get("name")), _norm(h.get("host"))} - {""}
            word = re.compile(rf"(?<![\w-]){re.escape(h['name'])}(?![\w-])", re.I)
            own = [t for t in recent if _norm(_ticket_host(t.get("name"))) in keys
                   or word.search(t.get("name") or "")]
            if not own:
                out.append(f"{h['name']}: no tickets in the latest {len(recent)} helpdesk tickets.")
                continue
            still_open = [t for t in own if t.get("status") not in (5, 6)]
            out.append(f"{h['name']}: {len(own)} ticket(s) in the latest {len(recent)} checked, "
                       + (f"{len(still_open)} still open" if still_open else "all solved or closed")
                       + ". Newest first:")
            for t in own[:5]:
                out.append(f"- #{t.get('id')} [{TICKET_STATUS.get(t.get('status'), '?')}] {t.get('name', 'Untitled')} "
                           f"(opened {str(t.get('date_creation', ''))[:16]})")
        return "\n".join(out)

    @tool(return_direct=True)
    async def host_tickets(name: str) -> str:
        """Helpdesk (GLPI) tickets raised for ONE host/server: how many, how many are still
        open, and the newest ones with alert, status and date, plus its open problems.
        Use for "any ticket for X", "issues on X", "X ke tickets". name can be part of the host name."""
        out = await _host_tickets(name)
        if asks_usage:
            out = await _host_metrics(name) + "\n\n" + out
        return out

    @tool(return_direct=True)
    async def ticket_details(ticket_id: int) -> str:
        """Full details of ONE helpdesk ticket by its number/ID, e.g. "ticket 4247",
        "#4247", "4247 ke bare mai batao": title, status, priority, dates, description,
        requester, assigned technician/group, who solved it, latest follow-ups and the solution."""
        try:
            t = await glpi.get_ticket_detail(int(ticket_id), entity_id)
        except Exception:
            return "Error: helpdesk system did not respond."
        if not t or not t.get("id"):
            return f"No ticket #{ticket_id} found (or it belongs to another customer)."
        try:
            followups, solutions, actors, groups = await asyncio.gather(
                glpi.get_ticket_sub(int(ticket_id), "ITILFollowup", entity_id),
                glpi.get_ticket_sub(int(ticket_id), "ITILSolution", entity_id),
                glpi.get_ticket_sub(int(ticket_id), "Ticket_User", entity_id),
                glpi.get_ticket_sub(int(ticket_id), "Group_Ticket", entity_id),
            )
        except Exception:
            followups, solutions, actors, groups = [], [], [], []

        def _int(v):
            try:
                return int(v)
            except (TypeError, ValueError):
                return 0

        def _date(v):
            return str(v)[:16] if v and str(v) != "None" else None

        async def _who(user_id) -> str:
            uid = _int(user_id)
            if not uid:
                return "?"
            try:
                name = await glpi.get_user_name(uid)
            except Exception:
                return f"User {uid}"
            # The integration's own account: say so, not a person's name.
            return "Zabbix automation" if name == settings.GLPI_USER else name

        async def _group(group_id) -> str:
            try:
                return await glpi.get_group_name(_int(group_id))
            except Exception:
                return f"Group {group_id}"

        # Ticket_User / Group_Ticket type: 1 requester, 2 assigned, 3 observer
        requesters = [await _who(a.get("users_id")) for a in actors if _int(a.get("type")) == 1 and _int(a.get("users_id"))]
        assigned = ([await _who(a.get("users_id")) for a in actors if _int(a.get("type")) == 2 and _int(a.get("users_id"))]
                    + [await _group(g.get("groups_id")) for g in groups if _int(g.get("type")) == 2 and _int(g.get("groups_id"))])

        rows = [f"Ticket #{t['id']}: {t.get('name', 'Untitled')}",
                f"Status: {TICKET_STATUS.get(_int(t.get('status')), '?')}, "
                f"priority: {TICKET_PRIORITY.get(_int(t.get('priority')), 'Medium')}",
                f"Opened: {_date(t.get('date')) or _date(t.get('date_creation')) or '?'}"]
        if _date(t.get("time_to_resolve")):
            rows.append(f"Resolve-by (SLA): {_date(t.get('time_to_resolve'))}")
        if _date(t.get("solvedate")):
            rows.append(f"Solved: {_date(t['solvedate'])}")
        if _date(t.get("closedate")):
            rows.append(f"Closed: {_date(t['closedate'])}")
        if _date(t.get("date_mod")):
            rows.append(f"Last updated: {_date(t['date_mod'])}")
        if t.get("itilcategories_id") not in (None, 0, "0", ""):
            rows.append(f"Category: {t['itilcategories_id']}")
        if requesters:
            rows.append("Requester: " + ", ".join(requesters))
        rows.append("Assigned to: " + (", ".join(assigned) if assigned else "nobody (not assigned)"))
        rows.append("Description: " + (_plain_text(t.get("content"), 500) or "-"))
        sols = [s for s in solutions if _int(s.get("status")) != 4]
        if sols:
            s = max(sols, key=lambda x: str(x.get("date_creation", "")))
            rows.append(f"Solved by: {await _who(s.get('users_id'))}")
            rows.append(f"Solution ({_date(s.get('date_creation'))}): {_plain_text(s.get('content'), 400)}")
        if followups:
            latest = sorted(followups, key=lambda f: str(f.get("date", "")), reverse=True)[:3]
            rows.append(f"Follow-ups: {len(followups)} (newest {len(latest)}):")
            for f in latest:
                rows.append(f"- {_date(f.get('date'))} by {await _who(f.get('users_id'))}: {_plain_text(f.get('content'), 300)}")
        if settings.RAG_SEARCH_URL:
            # Knowledge base (pgvector): this ticket's indexed incident, looked
            # up by ticket number, plus similar past incidents. Best effort --
            # the GLPI details above are the answer either way.
            try:
                knowledge = _format_knowledge(await _rag_search(f"ticket #{t['id']} {t.get('name', '')}", hostgroup, 3), 300)
            except Exception:
                knowledge = ""
            if knowledge:
                rows.append("Knowledge base:\n" + knowledge)
        return "\n".join(rows)

    @tool(return_direct=True)
    async def sla_summary(month: int = 0, year: int = 0) -> str:
        """Uptime / SLA % for a calendar month: overall uptime and the least available hosts.
        month 1-12 and year like 2026; leave both 0 for the current month."""
        from routers.sla import get_sla  # same computation as the SLA page
        try:
            report = await get_sla(month=month or None, year=year or None, current_user=user)
        except Exception:
            return "Error: could not compute SLA."
        if report.no_data:
            return f"SLA for {report.period}: {report.data_warning}"
        rows = [f"SLA for {report.period}: overall uptime {report.overall_uptime:.2f}% "
                f"across {len(report.entries)} hosts"]
        below = [e for e in report.entries if e.uptime_pct < 100]
        if below:
            rows.append(f"Hosts below 100% ({len(below)}, worst first):")
            for e in below[:8]:
                rows.append(f"- {e.host}: {e.uptime_pct:.2f}% ({e.downtime_minutes} min down, {e.incidents} incidents)")
        else:
            rows.append("Every host had 100% uptime.")
        if report.data_warning:
            rows.append(f"Note: {report.data_warning}")
        return "\n".join(rows)

    @tool(return_direct=True)
    async def nvr_search(query: str) -> str:
        """Live CCTV / NVR / camera status: cameras online/offline, recording/not
        recording, uptime and HDD health. Use it for EVERY CCTV/NVR/camera question:
        overall ("what is the status of cctv/nvr"), one NVR or site ("wilson garden
        nvr", "bikaner cameras"), one camera ("ahmedabad lobby camera"), or one kind
        of problem ("offline cameras", "cameras not recording", "hdd problem", "nvr
        not reachable"). query is a few English keywords, even when the user writes
        Hindi or Hinglish ("bikaner ka camera band hai kya" -> "bikaner cameras")."""
        # Values always come live from Zabbix (never older than the last NVR
        # poll). The RAG store (rca-service, nvr_status chunks re-indexed every
        # 5 min) finds the NVR when the question names no NVR but a camera or
        # place ("lobby camera", "whitefield"), and is the fallback text when
        # Zabbix does not answer.
        try:
            live = await get_nvr_status(hostgroup)
        except Exception:
            try:
                results = await _rag_search(query, hostgroup, 4, sources=["nvr_status"])
            except Exception:
                results = []
            if not results:
                return "Error: monitoring system did not respond."
            return ("Monitoring did not respond. Last stored snapshot (up to 5 min old, say so):\n"
                    + "\n\n".join(r["content"] for r in results))
        if not live:
            return "No NVRs are monitored."

        stamp = f"CCTV/NVR status (live, {datetime.now().strftime('%d-%b %H:%M')}):"
        if message:
            # Names in the model's query count only if the user typed them: the 1.5B
            # model copies examples from this docstring ("NVR ka status batao" ->
            # query "bikaner nvr") and then only Bikaner was shown.
            seen = _words(f"{message} {earlier}")
            query = " ".join(w for w in _words(query) if w in seen or w in _NVR_TOPIC_WORDS
                             or w in _NVR_QUERY_GENERIC)
        q_words = {_NVR_CITY_ALIASES.get(w, w) for w in _words(f"{query} {message}")
                   if len(w) >= 3 and w not in _NVR_QUERY_GENERIC}
        picked = _nvr_pick(live, query) or _nvr_pick(live, message)
        if not picked and q_words and not (_words(f"{query} {message}") & set(_NVR_TOPIC_WORDS)):
            # A camera or place name that is not part of an NVR name
            try:
                results = await _rag_search(query, hostgroup, 4, sources=["nvr_status"])
            except Exception:
                results = []
            by_name = {r["name"]: r for r in live}
            for res in results:
                r = by_name.get(res.get("host_name"))
                if r and r not in picked:
                    picked.append(r)
        if picked:
            out = [stamp] + [_nvr_detail(r, full=len(picked) == 1, cam_words=q_words) for r in picked[:4]]
            if len(picked) > 4:
                out.append(f"... and {len(picked) - 4} more NVRs match; ask with a more specific name.")
            return "\n\n".join(out)
        topics = list(dict.fromkeys(_NVR_TOPIC_WORDS[w] for w in _words(query) if w in _NVR_TOPIC_WORDS))
        if "offline" in topics and "nodata" not in topics and _words(message or query) & {"nvr", "nvrs"}:
            topics.append("nodata")
        if topics:
            return "\n\n".join([stamp, _nvr_fleet(live, "summary")]
                               + [_nvr_fleet(live, t, skip_nodata=t == "recording" and "offline" in topics)
                                  for t in topics])
        # "what is the status of cctv/nvr": everything
        return stamp + "\n\n" + _nvr_overview(live)

    @tool(return_direct=True)
    async def nvr_status() -> str:
        """Live CCTV / NVR status of ALL NVRs at once: totals, every offline / not
        recording camera, HDD problems, unreachable NVRs, and per NVR the uptime,
        cameras online, recording and HDD."""
        try:
            rows = await get_nvr_status(hostgroup)
        except Exception:
            return "Error: monitoring system did not respond."
        if not rows:
            return "No NVRs are monitored."
        stamp = f"CCTV/NVR status (live, {datetime.now().strftime('%d-%b %H:%M')}):"
        named = _nvr_pick(rows, message)
        if named:
            # The user named NVRs but the model picked this tool: answer about those
            return "\n\n".join([stamp] + [_nvr_detail(r, full=len(named) == 1) for r in named[:4]])
        return stamp + "\n\n" + _nvr_overview(rows)

    @tool(return_direct=True)
    async def internet_links() -> str:
        """Status of the ISP / WAN internet links on the firewalls (up/down/no traffic,
        download/upload Mbps, utilization, latency) and whether the internet is reachable."""
        try:
            links, checks = await asyncio.gather(zabbix.get_wan_links(), zabbix.get_internet_checks())
        except Exception:
            return "Error: monitoring system did not respond."
        if not links and not checks:
            return "No ISP/WAN link monitoring is set up."
        rows = []
        for w in links:
            parts = [f"{w['link_name']} at {w['site']}: {w['status'].upper().replace('_', ' ')}"]
            if w.get("bandwidth_in_mbps") is not None:
                parts.append(f"down {w['bandwidth_in_mbps']} / up {w.get('bandwidth_out_mbps')} Mbps")
            if w.get("utilization_pct") is not None:
                parts.append(f"{w['utilization_pct']}% utilized")
            if w.get("latency_ms") is not None:
                parts.append(f"latency {w['latency_ms']} ms")
            if w.get("packet_loss_pct"):
                parts.append(f"loss {w['packet_loss_pct']}%")
            rows.append("- " + ", ".join(parts))
        for c in checks:
            rows.append(f"- Internet check {c['target']}: {c['status']}"
                        + (f", {c['latency_ms']} ms" if c.get("latency_ms") is not None else ""))
        return "\n".join(rows)

    @tool(return_direct=True)
    async def host_rca(name: str, period: Literal["24h", "7d", "30d"] = "7d") -> str:
        """Root cause analysis (RCA) of a host's recent problems: why it went down or
        alerted, the likely cause and recommended action. Use for "why did X go down",
        "root cause of the last problem on X", "RCA for X". name can be part of the host name."""
        try:
            hosts = await zabbix.get_hosts(hostgroup)
        except Exception:
            return "Error: monitoring system did not respond."
        matches, note = _resolve_hosts(hosts, _user_host(name))
        if not matches:
            return note
        if len(matches) > 3:
            return (f"{len(matches)} hosts match '{name}': "
                    + ", ".join(h["name"] for h in matches[:10]) + ". Ask with a more specific name.")
        back = METRIC_PERIODS[period][0]
        try:
            events = await zabbix.get_rca_events([h["hostid"] for h in matches], int(time.time()) - back)
        except Exception:
            return "Error: monitoring system did not respond."
        names = ", ".join(h["name"] for h in matches)
        pats = [r for t, (q, r) in _TOPIC_RES.items() if t != "down" and q.search(message or "")]
        if pats and events:
            on_topic = [e for e in events if any(r.search(e.get("name", "")) for r in pats)]
            if on_topic:
                events = on_topic
            else:
                note += "No analysis about that topic; other recent problems: "
        if not events:
            return note + f"No root cause analysis found for {names} in the last {period}."
        rows = [note + f"Root cause analyses for {names}, last {period}: {len(events)} problem(s)"
                + (" (showing newest 4)" if len(events) > 4 else "")]
        seen: set[str] = set()
        for e in events[:4]:
            host = e["hosts"][0]["name"] if e.get("hosts") else "Unknown"
            state = "resolved" if e.get("r_eventid", "0") != "0" else "still open"
            rows.append(f"\n{host}: {e.get('name', '?')} ({_fmt_age(e.get('clock'))} ago, {state})")
            for msg in e["rca"][:2]:
                # The model reads this: keep it short. "(reused -- ...)" means
                # rca-service copied an earlier occurrence's analysis.
                msg = re.sub(r"^\[RCA-Bot\]\s*\(reused[^)]*\)\s*",
                             "Analysis (copied from an earlier occurrence of this alert): ", msg)
                msg = re.sub(r"^\[RCA-Bot\]\s*", "Analysis: ", msg)
                msg = re.sub(r"^\[RCA\]\s*", "Correlation: ", msg)
                msg = msg.strip()[:450]
                if msg in seen:
                    # A flapping alert repeats one analysis: don't spend the
                    # small model's context on copies.
                    rows.append("  (same analysis as above)")
                    continue
                seen.add(msg)
                rows.append("  " + msg.replace("\n", "\n  "))
        return "\n".join(rows)

    @tool(return_direct=True)
    async def search_knowledge(query: str) -> str:
        """Search the SOP library (standard operating procedures), team runbooks, host
        details (name, IP, groups), the incident history of every alert (how many times,
        when, how long, tickets), what an alert means, and past root cause analyses. Always use it for
        SOP / procedure / steps / how-to questions ("SOP for zabbix agent install on
        windows", "AWS VPC peering steps"), and for "has this happened before", "similar
        problems", "why does X keep happening", "how was it fixed last time" (Hinglish: "pehle
        bhi hua tha", "dobara kyu ho raha", "last time kaise fix hua") or "which host
        has IP 10.x.x.x". query is a few English keywords, even when the user writes Hindi
        or Hinglish ("linux pe agent kaise daale" -> "install zabbix agent linux"), e.g.
        "switch port link down", an IP address, or a ticket number like "ticket 4245"."""
        try:
            results = await _rag_search(query, hostgroup, 4)
        except Exception:
            return "Error: knowledge search is not available right now."
        # Shown as-is now: an NVR status snapshot here would read as live status
        # (live NVR status comes only from nvr_search).
        results = [r for r in results if r.get("source") != "nvr_status"]
        if not results:
            return f"No SOPs, runbooks or past incidents found for '{query}'."
        return _format_knowledge_direct(results)

    @tool(return_direct=True)
    async def web_search(query: str) -> str:
        """Search the public web for general technical information: what an error
        message or code means, vendor documentation, how to fix or configure a device or
        software. Only when search_knowledge found nothing. Never for the state of our
        hosts, NVRs, tickets or metrics. query is a few English keywords without host
        names or IPs, e.g. "hikvision nvr hdd error abnormal", "zabbix agent
        unsupported item key vfs.fs"."""
        try:
            # A page seen for the first time is fetched and embedded (~5 s per
            # page on this CPU); cached pages answer in a few seconds.
            async with httpx.AsyncClient(timeout=120) as client:
                resp = await client.post(settings.WEB_SEARCH_URL, json={"query": query})
        except Exception:
            return "Error: web search is not available right now."
        if resp.status_code == 400:
            return ("Web search needs a more specific query (host names and IPs are removed). "
                    "Try the exact error text and the vendor, e.g. \"hikvision nvr hdd abnormal\".")
        if not resp.is_success:
            return ("Web search is not available right now (the search engines did not answer). "
                    "Please try again in a few minutes.")
        data = resp.json()
        results, passages = data.get("results", []), data.get("passages", [])
        searched = data.get("query") or query
        if not results:
            return (f"No relevant web results for \"{searched}\". "
                    "Try the exact error text and the vendor name.")
        # Shown to the user as-is (return_direct), not rewritten by the model.
        rows = [f"**From the web: \"{searched}\"** "
                "(public internet, not verified -- check the source before acting)", ""]
        if passages:
            for p in passages:
                rows += [f"**{p['title']}**", "", p["text"], "", f"Source: {p['url']}", "", "---", ""]
            shown = {p["url"] for p in passages}
            more = [r for r in results if r["url"] not in shown]
            if more:
                rows += ["More results:"] + [f"- {r['title']}: {r['url']}" for r in more]
        else:
            # Pages could not be read (blocked, JS-only): the engines' snippets.
            for i, r in enumerate(results, 1):
                rows += [f"{i}. **{r['title']}**", f"   {r['snippet']}", f"   Source: {r['url']}", ""]
        return "\n".join(rows).rstrip()

    if user.tenant and user.tenant.nvr_only and not user.is_admin:
        # NVR-only customer: no helpdesk/SLA (GLPI entity isn't theirs) and no
        # WAN links (not tenant-scoped); everything else is already pinned to
        # the tenant's hostgroup.
        @tool(return_direct=True)
        async def search_knowledge(query: str) -> str:
            """Past incidents of your NVRs/cameras: how many times an alert happened, when,
            how long, past root cause analyses and what an alert means."""
            try:
                results = await _rag_search(query, hostgroup, 4,
                                            sources=["incident_history", "zabbix_rca", "alert_kb"])
            except Exception:
                return "Error: knowledge search is not available right now."
            if not results:
                return f"No past incidents found for '{query}'."
            for r in results:
                r["content"] = re.sub(r"(?m)^\s*(GLPI ticket|Same alert again later).*\n?", "", r.get("content", ""))
                r["content"] = re.sub(r"\s*\(?tickets?:?\s*#\d+(?:,\s*#\d+)*\)?", "", r["content"])
            return _format_knowledge_direct(results)

        return [nvr_search, nvr_status, list_open_problems, check_host, hosts_overview, host_metrics, host_rca,
                search_knowledge]
    # nvr_search reads live Zabbix data; RAG only helps it find the NVR
    tools = [list_open_problems, check_host, hosts_overview, host_metrics, nvr_search, nvr_status,
             tickets_overview, host_tickets, ticket_details, sla_summary, internet_links, host_rca]
    if settings.RAG_SEARCH_URL:
        tools.append(search_knowledge)
    if settings.WEB_SEARCH_URL and user.is_admin:
        tools.append(web_search)
    return tools


def _line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False) + "\n"


@router.post("/chat")
async def chat(req: ChatRequest, current_user: User = Depends(get_current_user)):
    if not settings.LLM_ENABLED:
        raise HTTPException(status_code=503, detail="AI Assistant is disabled")

    # Old assistant turns are mostly tool output shown as-is (long NVR/problem
    # lists); every char is re-read by the CPU model on the next question.
    messages = [(t.role, t.content if t.role == "user" else t.content[:HISTORY_ASSISTANT_CHARS])
                for t in req.history[-MAX_HISTORY:]]
    messages.append(("user", req.message))

    async def stream():
        try:
            await asyncio.wait_for(llm_slot.acquire(), timeout=settings.LLM_QUEUE_WAIT_SECONDS)
        except asyncio.TimeoutError:
            yield _line({"type": "error", "message": "The assistant is busy with another question. Please try again in a minute."})
            return

        queue: asyncio.Queue = asyncio.Queue()

        async def run_agent():
            from langchain.agents import create_agent
            from langgraph.errors import GraphRecursionError

            try:
                # 800: a full CCTV/NVR status answer got cut off at the 512 default
                earlier = " ".join(t.content for t in req.history[-MAX_HISTORY:] if t.role == "user")
                tools = _build_tools(current_user, req.message, earlier)
                direct_tools = {t.name for t in tools if t.return_direct}
                by_name = {t.name: t for t in tools}
                route = None
                if ("search_knowledge" in by_name and not _SOP_NOT_DIRECT_RE.search(req.message)
                        and (_SOP_DIRECT_RE.search(req.message) or _HISTORY_DIRECT_RE.search(req.message))):
                    route = "search_knowledge"
                elif ("nvr_search" in by_name and _NVR_DIRECT_RE.search(req.message)
                        and not _NVR_NOT_DIRECT_RE.search(req.message)):
                    route = "nvr_search"
                if _CAPABILITY_RE.search(req.message):
                    await queue.put({"type": "token", "text": OFF_TOPIC_REPLY})
                    return
                fixed = await _direct_answer(req.message, current_user, by_name)
                if fixed:
                    await queue.put({"type": "tool", "name": fixed[0]})
                    await queue.put({"type": "token", "text": fixed[1]})
                    return
                if route:
                    await queue.put({"type": "tool", "name": route})
                    await queue.put({"type": "token", "text": await by_name[route].ainvoke({"query": req.message})})
                    return
                agent = create_agent(chat_model(num_predict=800, model=settings.ASSISTANT_LLM_MODEL), tools, system_prompt=SYSTEM_PROMPT.format(
                    company=settings.PORTAL_COMPANY_NAME, today=datetime.now().strftime("%Y-%m-%d")))
                # 8 steps = at most ~3 tool rounds; stops a small model looping.
                # Data tools are return_direct: their output IS the answer (the small
                # model copying it was slow and changed numbers). Held until the run
                # ends: if a non-direct tool ran in the same round, the model writes
                # the answer instead and these are dropped.
                direct: list[str] = []
                said = False
                # Model text is held until a tool is called (then grounded) or the
                # run ends (then only small talk may pass, see _SMALL_TALK_RE).
                tool_called = False
                held: list[str] = []
                async for chunk, meta in agent.astream({"messages": messages}, stream_mode="messages",
                                                       config={"recursion_limit": 8}):
                    if meta.get("langgraph_node") == "tools":
                        if (getattr(chunk, "name", "") in direct_tools
                                and isinstance(chunk.content, str) and chunk.content):
                            direct.append(chunk.content)
                        continue
                    if meta.get("langgraph_node") != "model":
                        continue
                    if isinstance(chunk.content, str) and chunk.content.strip():
                        direct.clear()
                    for tc in getattr(chunk, "tool_call_chunks", None) or []:
                        if tc.get("name"):
                            tool_called = True
                            await queue.put({"type": "tool", "name": tc["name"]})
                    if tool_called and held:
                        await queue.put({"type": "token", "text": "".join(held)})
                        held.clear()
                    if isinstance(chunk.content, str) and chunk.content:
                        said = said or bool(chunk.content.strip())
                        if tool_called:
                            await queue.put({"type": "token", "text": chunk.content})
                        else:
                            held.append(chunk.content)
                if held:
                    text = "".join(held) if _SMALL_TALK_RE.search(req.message) else OFF_TOPIC_REPLY
                    await queue.put({"type": "token", "text": text})
                elif direct:
                    await queue.put({"type": "token", "text": "\n\n".join(direct)})
                elif not said:
                    # The small model sometimes ends with neither a tool call nor text.
                    await queue.put({"type": "token", "text": (
                        "Sorry, I could not answer that. Please ask again with the host, NVR "
                        "or ticket name, e.g. \"DB01 ka CPU\", \"bikaner nvr status\", \"ticket 1234\".")})
            except GraphRecursionError:
                await queue.put({"type": "error", "message": "Could not finish this answer. Please ask a simpler question."})
            except Exception:
                await queue.put({"type": "error", "message": "The AI model is not available right now."})
            finally:
                await queue.put(None)

        task = asyncio.create_task(run_agent())
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=PING_SECONDS)
                except asyncio.TimeoutError:
                    yield _line({"type": "ping"})
                    continue
                if item is None:
                    break
                yield _line(item)
            yield _line({"type": "done"})
        finally:
            # Client went away (or we finished): stop generating, free the CPU slot.
            task.cancel()
            llm_slot.release()

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        # Tells nginx-proxy not to buffer, so tokens reach the browser live.
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )
