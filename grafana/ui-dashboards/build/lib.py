"""Shared helpers for building the VictoriaMetrics-backed Grafana dashboards."""
import json

DS = {"type": "prometheus", "uid": "victoriametrics"}

_id = [0]
def nid():
    _id[0] += 1
    return _id[0]

def tgt(expr, ref="A", legend=None, instant=False, fmt=None):
    t = {"datasource": DS, "expr": expr, "refId": ref, "range": not instant, "instant": instant}
    if legend: t["legendFormat"] = legend
    if fmt: t["format"] = fmt
    return t

def row(title, y):
    return {"type": "row", "title": title, "id": nid(), "collapsed": False,
            "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []}

def thresholds(*steps):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for c, v in steps]}

PCT_TH = thresholds(("green", None), ("orange", 75), ("red", 90))

def vmap(pairs):
    return [{"type": "value", "options": {str(k): {"text": t, "color": c, "index": i}
                                           for i, (k, t, c) in enumerate(pairs)}}]

UP_MAP = vmap([(1, "UP", "green"), (0, "DOWN", "red")])
SNMP_MAP = vmap([(1, "Available", "green"), (2, "Unavailable", "red"), (0, "Unknown", "orange")])
AGENT_MAP = SNMP_MAP
NODATA_ZERO = vmap([(0, "No data", "text")])

def stat(title, expr, x, y, w=4, h=4, unit="none", th=None, desc="", decimals=None, mappings=None):
    d = {"unit": unit, "thresholds": th or thresholds(("blue", None)), "color": {"mode": "thresholds"}}
    if decimals is not None: d["decimals"] = decimals
    if mappings: d["mappings"] = mappings
    return {"type": "stat", "title": title, "id": nid(), "datasource": DS, "description": desc,
            "gridPos": {"h": h, "w": w, "x": x, "y": y},
            "fieldConfig": {"defaults": d, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "values": False},
                        "colorMode": "background", "graphMode": "none", "textMode": "value"},
            "targets": [tgt(expr, instant=True)]}

def ts(title, targets, x, y, w=12, h=8, unit="none", desc="", maxv=None, draw="line", legend_right=True):
    d = {"unit": unit, "custom": {"lineWidth": 1, "fillOpacity": 10, "showPoints": "never",
                                   "spanNulls": 300000, "drawStyle": draw},
         "color": {"mode": "palette-classic"}}
    if maxv is not None: d["max"] = maxv; d["min"] = 0
    return {"type": "timeseries", "title": title, "id": nid(), "datasource": DS, "description": desc,
            "gridPos": {"h": h, "w": w, "x": x, "y": y},
            "fieldConfig": {"defaults": d, "overrides": []},
            "options": {"legend": {"displayMode": "table", "placement": "right" if legend_right else "bottom",
                                   "calcs": ["lastNotNull", "max", "mean"]},
                        "tooltip": {"mode": "multi", "sort": "desc"}},
            "targets": targets}

def timeline(title, targets, x, y, w, h, mappings, th, desc=""):
    return {"type": "state-timeline", "title": title, "id": nid(), "datasource": DS, "description": desc,
            "gridPos": {"h": h, "w": w, "x": x, "y": y},
            "fieldConfig": {"defaults": {"mappings": mappings, "color": {"mode": "thresholds"}, "thresholds": th,
                                         "custom": {"fillOpacity": 80, "lineWidth": 0}}, "overrides": []},
            "options": {"showValue": "never", "mergeValues": True, "rowHeight": 0.8,
                        "legend": {"showLegend": False}, "tooltip": {"mode": "single"}},
            "targets": targets}

def bargauge(title, expr, x, y, w, h, unit, th, desc="", legend="{{host}}"):
    return {"type": "bargauge", "title": title, "id": nid(), "datasource": DS, "description": desc,
            "gridPos": {"h": h, "w": w, "x": x, "y": y},
            "fieldConfig": {"defaults": {"unit": unit, "thresholds": th, "color": {"mode": "thresholds"}, "min": 0},
                            "overrides": []},
            "options": {"orientation": "horizontal", "displayMode": "gradient", "showUnfilled": True,
                        "reduceOptions": {"calcs": ["lastNotNull"], "values": False}},
            "targets": [tgt(expr, instant=True, legend=legend)]}

def text(title, content, x, y, w, h):
    return {"type": "text", "title": title, "id": nid(), "gridPos": {"h": h, "w": w, "x": x, "y": y},
            "options": {"mode": "markdown", "content": content}}

def col(name, props):
    return {"matcher": {"id": "byName", "options": name}, "properties": props}

def cell_bg():
    return {"id": "custom.cellOptions", "value": {"type": "color-background"}}

def pct_gauge():
    return [{"id": "unit", "value": "percent"}, {"id": "min", "value": 0}, {"id": "max", "value": 100},
            {"id": "thresholds", "value": PCT_TH},
            {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}]

def table(title, targets, x, y, w, h, key, rename, overrides, desc="", sort=None, order=None):
    """Instant-query table: every target is `max by (<key>...)`, rows are
    outer-joined on `key` so each host gets one row."""
    p = {"type": "table", "title": title, "id": nid(), "datasource": DS, "description": desc,
         "gridPos": {"h": h, "w": w, "x": x, "y": y},
         "fieldConfig": {"defaults": {"custom": {"align": "auto", "filterable": True}}, "overrides": overrides},
         "options": {"showHeader": True, "cellHeight": "sm"},
         "transformations": ([] if len(targets) == 1 else
                             [{"id": "joinByField", "options": {"byField": key, "mode": "outer"}}]) + [
             # joined frames carry one Time column per query (Time 1, Time 2, ...)
             {"id": "filterFieldsByName", "options": {"exclude": {"pattern": "^Time.*"}}},
             {"id": "organize", "options": {"renameByName": rename,
                                            "indexByName": order or {}}}],
         "targets": targets}
    if sort: p["options"]["sortBy"] = sort
    return p

def host_var(device_type, label):
    q = f'label_values(zabbix_host_alive{{device_type="{device_type}"}}, host)'
    return {"name": "host", "label": label, "type": "query", "datasource": DS,
            "query": {"query": q, "refId": "host"}, "definition": q,
            "refresh": 2, "multi": True, "includeAll": True, "allValue": ".*", "sort": 1,
            "current": {"selected": True, "text": ["All"], "value": ["$__all"]}}

def dashboard(uid, title, tags, panels, variables):
    return {"uid": uid, "title": title, "tags": tags, "timezone": "browser", "editable": True,
            "graphTooltip": 1, "refresh": "1m", "time": {"from": "now-6h", "to": "now"},
            "schemaVersion": 38, "templating": {"list": variables}, "panels": panels}

def save(d, path):
    json.dump(d, open(path, "w"), indent=2)
    print("panels", len(d["panels"]), "->", path)
