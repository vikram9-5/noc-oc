#!/usr/bin/env python3
"""Keep the Device Status dashboard in sync with the per-type dashboards.

Device Status has one collapsed row per device type (Server, Firewall, Switch,
Storage, AP) holding a copy of every panel of that type's dashboard, driven by
Device Status's own $host variable. This script rebuilds those rows from the
current type dashboards, so a change made to e.g. the Firewall dashboard shows
up in Device Status too. It writes the file only when something changed;
Grafana's file provisioner (30 s) then loads it.

Runs from root's crontab every 15 min (cron/zabbix-stack.cron).
Safe to run any time; rows/panels with ids 900 and 1000-5999 are owned by it.
"""
import copy, json, os, sys, time

B = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "grafana", "provisioning", "dashboards", "json")
F = os.path.join(B, "device-status.json")
DS = {"type": "prometheus", "uid": "victoriametrics"}
TYPES = [("Server", "server-monitoring.json", "server-monitoring-vm", 1000, "Server details"),
         ("Firewall", "firewall-monitoring.json", "firewall-monitoring-vm", 2000, "Firewall details"),
         ("Switch", "switch-monitoring.json", "switch-monitoring-vm", 3000, "Switch details"),
         ("Storage", "storage-monitoring.json", "storage-monitoring-vm", 4000, "Storage (NAS) details"),
         ("AP", "ap-monitoring.json", "ap-monitoring-vm", 5000, "Access Point details")]
OWNED = lambda pid: pid == 900 or 1000 <= int(pid) < 6000


def build():
    d = json.load(open(F))
    before = json.dumps(d, sort_keys=True)
    d["panels"] = [p for p in d["panels"] if not OWNED(p.get("id", 0))]

    if not any(v["name"] == "iface" for v in d["templating"]["list"]):
        q = 'label_values({__name__=~"zabbix_net_if_status_ifoperstatus_.*", host=~"$host"}, item)'
        d["templating"]["list"].append({
            "name": "iface", "label": "Interface", "type": "query", "datasource": DS, "definition": q,
            "query": {"query": q, "refId": "iface"}, "regex": "/Interface ([^(]*)\\(/", "refresh": 2, "sort": 1,
            "multi": True, "includeAll": True, "allValue": ".*", "hide": 0,
            "current": {"selected": True, "text": ["All"], "value": ["$__all"]}})

    y = max(p["gridPos"]["y"] + p["gridPos"]["h"] for p in d["panels"])
    d["panels"].append({
        "id": 900, "type": "table", "title": "Selected host(s) - open the matching row below", "datasource": DS,
        "gridPos": {"h": 6, "w": 24, "x": 0, "y": y},
        "targets": [{"datasource": DS, "refId": "A", "format": "table", "instant": True, "range": False,
                     "expr": 'max by (host, host_ip, device_type) (last_over_time(zabbix_host_alive{host=~"$host", device_type=~"$device_type"}[15m]))'}],
        "transformations": [{"id": "organize", "options": {"excludeByName": {"Time": True, "Value": True},
                             "indexByName": {"host": 0, "host_ip": 1, "device_type": 2},
                             "renameByName": {"host": "Host", "host_ip": "IP", "device_type": "Type (open this row below)"}}}],
        "fieldConfig": {"defaults": {"custom": {"align": "auto", "filterable": True}}, "overrides": []},
        "options": {"cellHeight": "sm", "showHeader": True}})
    y += 6

    links = []
    for dtype, fname, uid, off, title in TYPES:
        src = json.load(open(os.path.join(B, fname)))
        flat = []
        for p in src["panels"]:
            if p["type"] == "row":
                flat.extend(p.get("panels", []))
            else:
                flat.append(p)
        flat.sort(key=lambda p: (p["gridPos"]["y"], p["gridPos"]["x"]))
        top = min(p["gridPos"]["y"] for p in flat)
        inner = []
        for p in flat:
            q = copy.deepcopy(p)
            q["id"] = off + int(p["id"])
            q["gridPos"]["y"] = y + 1 + (p["gridPos"]["y"] - top)
            q.pop("libraryPanel", None)
            inner.append(q)
        # keep the row's open/closed state the user saved
        d["panels"].append({"id": off, "type": "row", "collapsed": True, "panels": inner,
                            "title": f"{title}  ({len(inner)} panels - same as the {dtype} dashboard)",
                            "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}})
        y += 1
        links.append({"title": f"{dtype} dashboard", "type": "link", "url": f"/grafana/d/{uid}", "includeVars": False,
                      "keepTime": True, "icon": "dashboard", "targetBlank": False, "tooltip": f"Open the {dtype} dashboard"})
    d["links"] = links

    ids = [p["id"] for p in d["panels"]] + [q["id"] for p in d["panels"] for q in p.get("panels", [])]
    if len(ids) != len(set(ids)):
        sys.exit("duplicate panel ids - not writing")

    version = d.get("version", 1)
    d["version"] = 0
    after = json.dumps(d, sort_keys=True)
    d["version"] = version
    chk = json.loads(before); chk["version"] = 0
    if json.dumps(chk, sort_keys=True) == after:
        return False
    d["version"] = version + 1
    tmp = F + ".tmp"
    json.dump(d, open(tmp, "w"), indent=2, ensure_ascii=False)
    os.replace(tmp, F)
    return True


if __name__ == "__main__":
    changed = build()
    print(time.strftime("%F %T"), "device-status:", "updated" if changed else "no change")
