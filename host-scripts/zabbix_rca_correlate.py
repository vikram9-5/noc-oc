#!/usr/bin/env python3
"""
RCA correlation engine: watches active Zabbix problems and, when a problem
on a "symptom" category host (Server/Storage/NVR/AP/Website) starts shortly
after a still-active problem on a "cause" category host (Firewall/Switch),
annotates the symptom event with an [RCA] message via event.acknowledge --
this shows directly in the Zabbix Problems view (expand the problem's
timeline) with zero custom UI, working around correlation.create's API
limitation (its "operations" only support close-old/close-new, not
mark-as-symptom, confirmed by testing against this Zabbix 7.4.6 instance).

Matching rule: for each open symptom-category problem S, pick the
most-recently-started open cause-category problem C where
C.clock <= S.clock <= C.clock + WINDOW_SECONDS. This is a heuristic (time
correlation across the category tag set by zabbix_category_tag.py, not real
network topology) -- good enough to surface probable root causes for a NOC
to confirm, not a guarantee.

Idempotent via a local state file (only re-annotates if the matched cause
changes) so this is safe to run frequently (see crontab: every 5 min).

Run: python3 zabbix_rca_correlate.py [--dry-run]
"""
import argparse
import json
import os
import pathlib
import ssl
import sys
import time
import urllib.request

ZABBIX_URL = "https://localhost/zabbix/api_jsonrpc.php"
STACK_DIR = pathlib.Path(__file__).resolve().parent.parent  # repo root (host-scripts/..)
STATE_FILE = STACK_DIR / ".state" / "zabbix_rca_state.json"
WINDOW_SECONDS = 1800  # 30 min: a symptom must start within this long of its cause

CAUSE_CATEGORIES = {"Firewall", "Switch"}
SYMPTOM_CATEGORIES = {"Server", "Storage", "NVR", "AP", "Website"}

def _load_env(path: str) -> dict:
    out = {}
    try:
        for line in pathlib.Path(path).read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except (FileNotFoundError, OSError):
        pass
    return out


_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE

# No persistent API token needed: log in fresh each run with the same
# Admin/zabbix credential the customer-portal-api container already uses
# (confirmed working) -- avoids managing a long-lived token file.
_env = _load_env(STACK_DIR / ".env")
_ZBX_USER = os.environ.get("ZABBIX_USER") or _env.get("ZABBIX_USER") or "Admin"
_ZBX_PASS = os.environ.get("ZABBIX_PASSWORD") or _env.get("ZABBIX_PASSWORD") or "zabbix"
_TOKEN = None


def _login() -> str:
    global _TOKEN
    if _TOKEN:
        return _TOKEN
    req = urllib.request.Request(
        ZABBIX_URL,
        data=json.dumps({"jsonrpc": "2.0", "method": "user.login",
                          "params": {"username": _ZBX_USER, "password": _ZBX_PASS}, "id": 1}).encode(),
        headers={"Content-Type": "application/json-rpc"})
    with urllib.request.urlopen(req, context=_CTX, timeout=30) as r:
        res = json.loads(r.read().decode())
    if "error" in res:
        raise RuntimeError(f"Zabbix login failed: {res['error']}")
    _TOKEN = res["result"]
    return _TOKEN


def api(method: str, params) -> object:
    payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
    req = urllib.request.Request(
        ZABBIX_URL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json-rpc",
                 "Authorization": f"Bearer {_login()}"})
    with urllib.request.urlopen(req, context=_CTX, timeout=30) as r:
        res = json.loads(r.read().decode())
    if "error" in res:
        raise RuntimeError(f"{method}: {res['error']}")
    return res["result"]


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2))


def fmt_ts(clock: str) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(clock)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    problems = api("problem.get", {
        "output": ["eventid", "name", "clock", "objectid"],
        "selectTags": "extend",
    })

    def has_tag(p, tag, value=None) -> bool:
        return any(t["tag"] == tag and (value is None or t["value"] == value)
                   for t in p.get("tags", []))

    # Require scope=availability on BOTH sides -- a switch/firewall in a
    # merely degraded state (e.g. "half-duplex mode", scope=performance)
    # is not a credible cause for a downstream disk-space or memory alert.
    # Learned this the hard way: an earlier version without this filter
    # linked exactly that pair on real production data.
    tagged = [p for p in problems
              if has_tag(p, "category") and has_tag(p, "scope", "availability")]
    if not tagged:
        print("No active availability-scope problems with a category tag; nothing to correlate.")
        return 0

    trigger_ids = list({p["objectid"] for p in tagged})
    triggers = api("trigger.get", {
        "output": ["triggerid"],
        "triggerids": trigger_ids,
        "selectHosts": ["host", "name"],
    })
    host_by_trigger = {t["triggerid"]: (t["hosts"][0]["name"] if t["hosts"] else "?") for t in triggers}

    causes, symptoms = [], []
    for p in tagged:
        category = next(t["value"] for t in p["tags"] if t["tag"] == "category")
        entry = {**p, "category": category, "host": host_by_trigger.get(p["objectid"], "?")}
        if category in CAUSE_CATEGORIES:
            causes.append(entry)
        elif category in SYMPTOM_CATEGORIES:
            symptoms.append(entry)

    if not causes or not symptoms:
        print(f"{len(causes)} active cause-category problem(s), {len(symptoms)} "
              f"symptom-category problem(s) -- need both to correlate.")
        return 0

    state = load_state()
    annotated = 0
    for s in symptoms:
        s_clock = int(s["clock"])
        candidates = [c for c in causes
                      if int(c["clock"]) <= s_clock <= int(c["clock"]) + WINDOW_SECONDS]
        if not candidates:
            continue
        best = max(candidates, key=lambda c: int(c["clock"]))  # most recently started

        if state.get(s["eventid"]) == best["eventid"]:
            continue  # already annotated with this exact cause

        message = (f"[RCA] Likely caused by: {best['name']} on {best['host']} "
                   f"(started {fmt_ts(best['clock'])}, event #{best['eventid']})")
        print(f"  {'[DRY] ' if args.dry_run else ''}symptom #{s['eventid']} "
              f"({s['host']}: {s['name']}) <- cause #{best['eventid']} ({best['host']})")
        if not args.dry_run:
            api("event.acknowledge", {
                "eventids": [s["eventid"]],
                "action": 4,  # add message
                "message": message,
            })
            state[s["eventid"]] = best["eventid"]
        annotated += 1

    if not args.dry_run:
        save_state(state)
    print(f"\n{'Would annotate' if args.dry_run else 'Annotated'} {annotated} symptom event(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
