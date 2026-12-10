#!/usr/bin/env python3
"""
=============================================================================
zabbix_tagger.py  –  Comprehensive Zabbix Auto-Tagging Script
=============================================================================

Tags applied automatically:

  ON HOSTS:
    host          = <technical hostname>        → every problem shows the host
    hostgroup     = <group name>                → one per group the host belongs to
    customer      = <derived from hostgroup>    → e.g. "Customer-AcmeCorp" → "AcmeCorp"
    env           = production|staging|dev|...  → derived from hostgroup/host name
    os            = linux|windows|network|...   → derived from hostgroup name
    service_type  = server|switch|router|...    → derived from hostgroup name
    site          = <name after "Location/">    → e.g. "Location/Ahmedabad" → "Ahmedabad"

  ON TRIGGERS:
    scope = availability    → ping, unreachable, not available, agent down, etc.
    scope = performance     → CPU, memory, disk, load, IOPS, latency, etc.
    scope = security        → login fail, SSH, brute, certificate, firewall, etc.
    scope = backup          → backup job, archive, dump, snapshot
    severity_label = <name> → mirrors the numeric severity as a human-readable tag

    corr_scope/corr_key     → feed the granular scripts/event_correlation.py rules
                              (interface/network/snmp/performance/service/storage/vpn).
                              corr_scope names which rule applies; corr_key is what
                              must match between an old and new event for them to be
                              considered "duplicates". See tag_correlation_scopes()
                              and tag_lld_correlation_prototypes() below for exactly
                              how each of the 7 categories is detected and scoped.

  ON HOSTGROUPS:
    Adds tag "customer" to each group whose name starts with "Customer-"

Safe to re-run: only ADDS missing tags, never removes or duplicates existing ones.
Can be run standalone (./zabbix_tagger.py) or via docker compose run --rm zabbix-automation.

Usage:
    ./zabbix_tagger.py [--dry-run] [--hosts-only] [--triggers-only] [--verbose]

Environment variables:
    ZABBIX_URL       (default: http://zabbix-web:8080/api_jsonrpc.php)
    ZABBIX_USER      (default: Admin)
    ZABBIX_PASSWORD  (default: zabbix)
=============================================================================
"""

import os
import sys
import re
import logging
import argparse
import requests

# ─── Logging ─────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("zabbix-tagger")

# ─── Config from environment ──────────────────────────────────────────────────
ZABBIX_URL      = os.environ.get("ZABBIX_URL",      "http://zabbix-web:8080/api_jsonrpc.php")
ZABBIX_USER     = os.environ.get("ZABBIX_USER",     "Admin")
ZABBIX_PASSWORD = os.environ.get("ZABBIX_PASSWORD", "zabbix")

# ─── Trigger scope patterns ───────────────────────────────────────────────────
SCOPE_RULES: list[tuple[str, list[str]]] = [
    ("availability", [
        r"unreachable", r"not available", r"unavailable", r"is down",
        r"no data", r"agent is unreachable", r"unavailable by icmp",
        r"ping", r"not responding", r"connection (refused|timed out|failed)",
        r"host.*down", r"node.*down", r"service.*down",
    ]),
    ("performance", [
        r"cpu (usage|utilization|load)", r"high cpu", r"processor",
        r"memory (usage|utilization|insufficient)", r"out of memory", r"swap",
        r"disk (space|usage|full|almost full)", r"filesystem",
        r"high load", r"load average",
        r"iops", r"latency", r"throughput", r"bandwidth",
        r"response time", r"slow", r"queue (depth|size)",
    ]),
    ("security", [
        r"login fail", r"authentication fail", r"brute.?force",
        r"ssh", r"unauthorized", r"certificate (expir|invalid)",
        r"firewall", r"intrusion", r"vulnerability",
        r"password", r"privilege escalation", r"sudo",
    ]),
    ("backup", [
        r"backup", r"archive", r"dump", r"snapshot",
        r"replica(tion)?", r"sync fail",
    ]),
]

SCOPE_RES = [
    (scope, re.compile("|".join(patterns), re.IGNORECASE))
    for scope, patterns in SCOPE_RULES
]

# ─── Host environment detection ───────────────────────────────────────────────
ENV_RULES: list[tuple[str, list[str]]] = [
    ("production",  [r"prod(uction)?", r"\bprd\b"]),
    ("staging",     [r"stag(ing)?", r"\bstg\b", r"\buat\b"]),
    ("development", [r"dev(elopment)?", r"\bdev\b"]),
    ("testing",     [r"test(ing)?", r"\bqat?\b"]),
    ("dr",          [r"\bdr\b", r"disaster.?recovery", r"failover"]),
    ("dmz",         [r"\bdmz\b"]),
]
ENV_RES = [(env, re.compile("|".join(pats), re.IGNORECASE)) for env, pats in ENV_RULES]

# ─── OS detection from hostgroup name ────────────────────────────────────────
OS_RULES: list[tuple[str, list[str]]] = [
    ("linux",   [r"linux", r"ubuntu", r"centos", r"rhel", r"debian", r"rocky"]),
    ("windows", [r"windows", r"win(srv)?"]),
    ("network", [r"network", r"switch(es)?", r"router", r"firewall", r"cisco"]),
    ("storage", [r"storage", r"nas", r"san", r"backup"]),
    ("vmware",  [r"vmware", r"vsphere", r"esxi"]),
    ("cloud",   [r"aws", r"azure", r"gcp", r"cloud"]),
]
OS_RES = [(os_name, re.compile("|".join(pats), re.IGNORECASE)) for os_name, pats in OS_RULES]

# ─── Service type detection ───────────────────────────────────────────────────
SERVICE_RULES: list[tuple[str, list[str]]] = [
    ("server",     [r"server", r"host"]),
    ("database",   [r"database", r"db", r"mysql", r"postgres", r"oracle", r"mongo"]),
    ("webserver",  [r"web(server)?", r"nginx", r"apache", r"iis", r"haproxy"]),
    ("switch",     [r"switch"]),
    ("router",     [r"router"]),
    ("firewall",   [r"firewall"]),
    ("container",  [r"docker", r"kubernetes", r"k8s", r"container"]),
]
SERVICE_RES = [(svc, re.compile("|".join(pats), re.IGNORECASE)) for svc, pats in SERVICE_RULES]

SEVERITY_LABELS = {0: "not_classified", 1: "information", 2: "warning", 3: "average", 4: "high", 5: "disaster"}

# ─── Granular event-correlation categories ────────────────────────────────────
# These feed the 7 rules in scripts/event_correlation.py. Every match gets a
# pair of tags: corr_scope (which rule) + corr_key (what must be identical
# between an old and a new event for them to be treated as duplicates).
#
# "interface" and "storage" are LLD-discovered (flags=4 -- Zabbix rejects
# trigger.update tag changes on the discovered instances themselves), so
# those two are tagged on the trigger PROTOTYPE instead, using the
# template's own LLD macro as the corr_key value (see
# tag_lld_correlation_prototypes()). The other five are regular triggers,
# tagged directly (see tag_correlation_scopes()).

# network: site-wide connectivity/ping failures (host.get flags==0 triggers)
CONNECTIVITY_RE = re.compile(
    r"unavailable by icmp|high icmp ping|website down or unreachable|"
    r"no route to host|connection (refused|timed out)",
    re.IGNORECASE,
)

# snmp: "No SNMP data collection" (host.get flags==0 triggers)
SNMP_FAIL_RE = re.compile(r"no snmp data collection", re.IGNORECASE)

# service: "<AppName>: Service is down/unavailable/restarted/..."
SERVICE_DOWN_RE = re.compile(
    r"^([\w .+\-]+):\s*(service is down|service is unavailable|"
    r"service has been restarted|service response time is too high|"
    r"failed to fetch .*(page|data))",
    re.IGNORECASE,
)

# performance: bucket by metric type so e.g. a CPU alert doesn't close a
# memory alert on the same host -- only genuine repeats of the same metric.
METRIC_RULES: list[tuple[str, "re.Pattern"]] = [
    ("cpu",       re.compile(r"cpu|processor|load average", re.IGNORECASE)),
    ("memory",    re.compile(r"memory|swap|heap", re.IGNORECASE)),
    ("disk_io",   re.compile(r"disk (i/o|read|write)|iops", re.IGNORECASE)),
    ("latency",   re.compile(r"latency|response time", re.IGNORECASE)),
    ("bandwidth", re.compile(r"bandwidth|throughput", re.IGNORECASE)),
]

# interface (LLD prototype): "... Interface {#IFNAME}(...): ..." style
# descriptions -- confirmed the macro used across every network template
# actually in use here (Cisco IOS, Network Generic Device, Windows, Linux).
IFACE_PROTOTYPE_RE = re.compile(r"Interface\s+(\{#\w+\})", re.IGNORECASE)

# storage (LLD prototype): "... FS [...{#FSNAME}...]: ..." -- Linux uses
# {#FSNAME} directly, Windows uses {#FSLABEL}({#FSNAME}); either way
# {#FSNAME} alone is enough to uniquely key a filesystem on its host.
FS_PROTOTYPE_RE = re.compile(r"FS\s*\[[^\]]*?(\{#FSNAME\})[^\]]*\]", re.IGNORECASE)

# vpn is not a separate tag -- it's the subset of "interface" events whose
# corr_key names a tunnel-style interface. event_correlation.py filters for
# these tokens with a Zabbix "contains" condition on corr_key instead.
VPN_IFACE_TOKENS = ["tun", "ipsec", "ppp", "wg", "gre", "vxlan"]

# ─── Zabbix API client ────────────────────────────────────────────────────────
class ZabbixClient:
    def __init__(self, url: str, user: str, password: str):
        self.url = url
        self.user = user
        self.password = password
        self._token: str | None = None
        self._req_id = 0

    def _post(self, method: str, params: dict, auth=True) -> any:
        self._req_id += 1
        headers = {"Content-Type": "application/json-rpc"}
        if auth and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": self._req_id}
        resp = requests.post(self.url, json=payload, headers=headers, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(f"Zabbix API error [{method}]: {data['error']['data']}")
        return data.get("result")

    def login(self):
        for params in ({"username": self.user, "password": self.password},
                       {"user": self.user, "password": self.password}):
            try:
                result = self._post("user.login", params, auth=False)
                if result:
                    self._token = result
                    log.info("✓ Authenticated with Zabbix API")
                    return
            except Exception:
                continue
        raise RuntimeError("Cannot authenticate with Zabbix API. Check credentials.")

    def call(self, method: str, params: dict) -> list | dict:
        return self._post(method, params)


# ─── Helpers ──────────────────────────────────────────────────────────────────
def has_tag(tags: list[dict], tag: str, value: str) -> bool:
    return any(t.get("tag") == tag and t.get("value") == value for t in tags)


def detect_env(text: str) -> str | None:
    for env, pattern in ENV_RES:
        if pattern.search(text):
            return env
    return None


def detect_os(text: str) -> str | None:
    for os_name, pattern in OS_RES:
        if pattern.search(text):
            return os_name
    return None


def detect_service(text: str) -> str | None:
    for svc, pattern in SERVICE_RES:
        if pattern.search(text):
            return svc
    return None


def extract_customer(group_name: str) -> str | None:
    """'Customer-AcmeCorp' → 'AcmeCorp', 'Customers/Acme' → 'Acme'"""
    m = re.match(r"(?:customer[s]?[-_/\s]+)(.+)", group_name, re.IGNORECASE)
    return m.group(1).strip() if m else None


def extract_site(group_name: str) -> str | None:
    """'Location/Ahmedabad' → 'Ahmedabad'. Used as the correlation key for
    the site-wide "network"/"snmp" event-correlation rules."""
    m = re.match(r"location[-_/\s]+(.+)", group_name, re.IGNORECASE)
    return m.group(1).strip() if m else None


def apply_tags(existing: list[dict], new_tags: list[tuple[str, str]], dry_run: bool) -> list[dict]:
    """Merge new (tag, value) pairs into existing list. Returns new full list."""
    result = list(existing)
    for tag, value in new_tags:
        if not has_tag(result, tag, value):
            result.append({"tag": tag, "value": str(value)})
    return result


# ─── Host tagging ─────────────────────────────────────────────────────────────
def tag_hosts(client: ZabbixClient, dry_run: bool) -> int:
    log.info("── Fetching all enabled hosts …")
    hosts = client.call("host.get", {
        "output": ["hostid", "host", "name"],
        "selectTags": ["tag", "value"],
        "selectHostGroups": ["groupid", "name"],
        "filter": {"status": 0},
    }) or []

    updated = 0
    for h in hosts:
        existing = h.get("tags", [])
        candidates: list[tuple[str, str]] = []

        # 1. host = <technical name>
        candidates.append(("host", h["host"]))

        groups = h.get("hostgroups", [])
        for g in groups:
            gname = g["name"]

            # 2. hostgroup = <group name>
            candidates.append(("hostgroup", gname))

            # 3. customer = <derived>
            customer = extract_customer(gname)
            if customer:
                candidates.append(("customer", customer))

            # 3b. site = <derived from "Location/..." groups>
            site = extract_site(gname)
            if site:
                candidates.append(("site", site))

            # 4. env (try both group name and host name)
            env = detect_env(gname) or detect_env(h["name"])
            if env:
                candidates.append(("env", env))

            # 5. os
            os_tag = detect_os(gname)
            if os_tag:
                candidates.append(("os", os_tag))

            # 6. service_type
            svc = detect_service(gname)
            if svc:
                candidates.append(("service_type", svc))

        new_tags = apply_tags(existing, candidates, dry_run)
        added = len(new_tags) - len(existing)

        if added > 0:
            log.info(f"  {'[DRY-RUN] ' if dry_run else ''}Host '{h['name']}': +{added} tag(s)")
            if not dry_run:
                client.call("host.update", {"hostid": h["hostid"], "tags": new_tags})
            updated += 1

    log.info(f"Host tagging complete: {updated}/{len(hosts)} host(s) {'would be ' if dry_run else ''}updated")
    return updated


# ─── Trigger tagging ─────────────────────────────────────────────────────────
def tag_triggers(client: ZabbixClient, dry_run: bool) -> int:
    log.info("── Fetching all triggers …")
    triggers = client.call("trigger.get", {
        "output": ["triggerid", "description", "priority", "flags"],
        "selectTags": ["tag", "value"],
    }) or []

    updated = 0
    for t in triggers:
        # flags == '4' means this trigger was created by low-level discovery
        # (e.g. per-interface triggers from SNMP LLD rules) -- Zabbix only
        # allows editing tags on the trigger *prototype* that spawned it, not
        # on the discovered trigger itself, so trigger.update rejects it.
        if t.get("flags") == "4":
            continue

        existing = t.get("tags", [])
        desc = t.get("description", "")
        candidates: list[tuple[str, str]] = []

        # scope tags
        for scope, pattern in SCOPE_RES:
            if pattern.search(desc):
                candidates.append(("scope", scope))

        # severity_label
        priority = int(t.get("priority", 0))
        sev_label = SEVERITY_LABELS.get(priority)
        if sev_label:
            candidates.append(("severity_label", sev_label))

        new_tags = apply_tags(existing, candidates, dry_run)
        added = len(new_tags) - len(existing)

        if added > 0:
            log.info(f"  {'[DRY-RUN] ' if dry_run else ''}Trigger '{desc[:70]}': +{added} tag(s)")
            if not dry_run:
                client.call("trigger.update", {"triggerid": t["triggerid"], "tags": new_tags})
            updated += 1

    log.info(f"Trigger tagging complete: {updated}/{len(triggers)} trigger(s) {'would be ' if dry_run else ''}updated")
    return updated


# ─── Granular event-correlation tagging ───────────────────────────────────────
def _host_tag_map(client: ZabbixClient) -> dict[str, dict[str, str]]:
    """hostid -> {tag_name: value}, from each host's tags as they stand right
    now (i.e. including whatever tag_hosts() already applied this run)."""
    hosts = client.call("host.get", {
        "output": ["hostid"],
        "selectTags": ["tag", "value"],
        "filter": {"status": 0},
    }) or []
    return {h["hostid"]: {t["tag"]: t["value"] for t in h.get("tags", [])} for h in hosts}


def tag_correlation_scopes(client: ZabbixClient, dry_run: bool) -> int:
    """Tag regular (non-LLD) triggers for 5 of the 7 event-correlation rules:
    network, snmp, performance, service. ("interface" and "storage" are
    LLD-discovered -- see tag_lld_correlation_prototypes().)

    network/snmp key on "site" (the host's "Location/<name>" hostgroup) since
    those two rules are meant to dedupe across a whole site, not one host.
    performance/service key on the host itself + the specific metric/app.
    """
    log.info("── Tagging triggers for granular event correlation …")
    host_tags = _host_tag_map(client)

    triggers = client.call("trigger.get", {
        "output": ["triggerid", "description", "flags"],
        "selectTags": ["tag", "value"],
        "selectHosts": ["hostid", "host"],
    }) or []

    updated = 0
    skipped_no_site = 0
    for t in triggers:
        if t.get("flags") == "4" or not t.get("hosts"):
            continue

        host = t["hosts"][0]
        desc = t.get("description", "")
        existing = t.get("tags", [])
        htags = host_tags.get(host["hostid"], {})
        site = htags.get("site")
        candidates: list[tuple[str, str]] = []

        if CONNECTIVITY_RE.search(desc):
            if site:
                candidates += [("corr_scope", "network"), ("corr_key", site)]
            else:
                skipped_no_site += 1

        if SNMP_FAIL_RE.search(desc):
            if site:
                device_class = htags.get("service_type") or htags.get("os") or "unclassified"
                candidates += [("corr_scope", "snmp"), ("corr_key", f"{site}:{device_class}")]
            else:
                skipped_no_site += 1

        m = SERVICE_DOWN_RE.match(desc)
        if m:
            app = m.group(1).strip()
            candidates += [("corr_scope", "service"), ("corr_key", f"{host['host']}:{app}")]

        for metric, pattern in METRIC_RULES:
            if pattern.search(desc):
                candidates += [("corr_scope", "performance"), ("corr_key", f"{host['host']}:{metric}")]
                break  # first matching metric bucket wins

        if not candidates:
            continue

        new_tags = apply_tags(existing, candidates, dry_run)
        added = len(new_tags) - len(existing)
        if added > 0:
            log.info(f"  {'[DRY-RUN] ' if dry_run else ''}Trigger '{desc[:70]}': +{added} correlation tag(s)")
            if not dry_run:
                client.call("trigger.update", {"triggerid": t["triggerid"], "tags": new_tags})
            updated += 1

    extra = f", {skipped_no_site} skipped (no 'site' tag -- host not in a Location/* group)" if skipped_no_site else ""
    log.info(f"Correlation tagging (regular triggers) complete: {updated} trigger(s) "
             f"{'would be ' if dry_run else ''}updated{extra}")
    return updated


def tag_lld_correlation_prototypes(client: ZabbixClient, dry_run: bool) -> int:
    """Tag trigger PROTOTYPES for the remaining 2 rules: interface, storage.

    Discovered trigger instances (flags=4, e.g. one per switch port or
    filesystem) reject trigger.update tag changes, so we tag the prototype
    instead with the template's own LLD macro ({#IFNAME}/{#FSNAME}) as the
    corr_key value. Zabbix resolves that macro per discovered instance at
    event time, so e.g. corr_key ends up as "SRV-DIST-SWITCH:gi5" on the
    real event without us ever touching gi5..gi28 individually.
    """
    log.info("── Tagging trigger prototypes (LLD) for granular event correlation …")
    hosts = client.call("host.get", {"output": ["hostid"], "filter": {"status": 0}}) or []
    hostids = [h["hostid"] for h in hosts]
    if not hostids:
        return 0

    prototypes = client.call("triggerprototype.get", {
        "output": ["triggerid", "description"],
        "hostids": hostids,
        "selectTags": ["tag", "value"],
    }) or []

    updated = 0
    for p in prototypes:
        desc = p.get("description", "")
        existing = p.get("tags", [])
        candidates: list[tuple[str, str]] = []

        m = IFACE_PROTOTYPE_RE.search(desc)
        if m:
            candidates += [("corr_scope", "interface"), ("corr_key", f"{{HOST.HOST}}:{m.group(1)}")]

        m = FS_PROTOTYPE_RE.search(desc)
        if m:
            candidates += [("corr_scope", "storage"), ("corr_key", f"{{HOST.HOST}}:{m.group(1)}")]

        if not candidates:
            continue

        new_tags = apply_tags(existing, candidates, dry_run)
        added = len(new_tags) - len(existing)
        if added > 0:
            log.info(f"  {'[DRY-RUN] ' if dry_run else ''}Trigger prototype '{desc[:70]}': +{added} correlation tag(s)")
            if not dry_run:
                client.call("triggerprototype.update", {"triggerid": p["triggerid"], "tags": new_tags})
            updated += 1

    log.info(f"Correlation tagging (LLD prototypes) complete: {updated} prototype(s) "
             f"{'would be ' if dry_run else ''}updated")
    return updated


# ─── Summary ─────────────────────────────────────────────────────────────────
def print_summary(client: ZabbixClient):
    """Print a quick overview of tags currently in use."""
    log.info("── Tag summary (sample of existing tags):")
    hosts = client.call("host.get", {
        "output": ["host"],
        "selectTags": ["tag", "value"],
        "filter": {"status": 0},
        "limit": 5,
    }) or []
    for h in hosts:
        tags = h.get("tags", [])
        tag_str = ", ".join(f"{t['tag']}={t['value']}" for t in tags[:8])
        log.info(f"  {h['host']}: [{tag_str}]")


# ─── Entry point ─────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Zabbix Auto-Tagger")
    parser.add_argument("--dry-run",       action="store_true", help="Show what would be changed, don't write")
    parser.add_argument("--hosts-only",    action="store_true", help="Only tag hosts")
    parser.add_argument("--triggers-only", action="store_true", help="Only tag triggers")
    parser.add_argument("--summary",       action="store_true", help="Print tag summary after run")
    parser.add_argument("--verbose",       action="store_true", help="Debug logging")
    args = parser.parse_args()

    if args.verbose:
        log.setLevel(logging.DEBUG)

    if args.dry_run:
        log.info("═══ DRY-RUN MODE — no changes will be written ═══")

    log.info(f"Connecting to {ZABBIX_URL} …")
    client = ZabbixClient(ZABBIX_URL, ZABBIX_USER, ZABBIX_PASSWORD)
    try:
        client.login()
    except RuntimeError as e:
        log.error(str(e))
        sys.exit(1)

    total_updated = 0
    if not args.triggers_only:
        total_updated += tag_hosts(client, args.dry_run)

    if not args.hosts_only:
        total_updated += tag_triggers(client, args.dry_run)
        total_updated += tag_correlation_scopes(client, args.dry_run)
        total_updated += tag_lld_correlation_prototypes(client, args.dry_run)

    if args.summary:
        print_summary(client)

    log.info(f"═══ Done. Total objects {'would be ' if args.dry_run else ''}updated: {total_updated} ═══")


if __name__ == "__main__":
    main()
