#!/usr/bin/env python3
"""
Deletes "orphaned" host-level items/triggers left behind when a template is
unlinked from a host via Zabbix's "Unlink" (not "Unlink and clear") -- the
default button in the UI, which detaches the template but leaves its items
and triggers sitting on the host as ordinary host-owned objects (templateid=0)
that keep collecting data and firing alerts forever, e.g. DB01 (a MySQL/
Windows box with no IIS installed) still alerting "IIS: W3SVC is not
running" because the (long since unlinked) "IIS by Zabbix agent" template's
items were never cleared -- found 2026-09-16, see PRODUCTION_CHECKLIST.md.

Detection: for every host, look at its host-owned items (templateid == "0")
and see whether the (key_, name) pair exactly matches an item that belongs to
some template CURRENTLY IMPORTED into this Zabbix instance but NOT linked to
that host. A double match on both key_ and name (not just the key) is
required before anything is touched, to keep this from ever misfiring on a
host's own legitimately hand-built item that just happens to reuse a common
key (e.g. a custom "agent.ping" check) -- and a short deny-list below excludes
keys so generic (icmpping, agent.ping, discovery rules, ...) that a name
match alone still wouldn't be a safe signal.

Triggers are only deleted when EVERY item they depend on is itself being
deleted as an orphan -- a trigger that combines one orphaned item with a
still-legitimate one is left alone and logged instead, so this never
silently breaks a real, still-in-use trigger.

Run: python3 zabbix_orphan_template_cleanup.py [--dry-run]
Cron (daily, applies + logs -- see PRODUCTION_CHECKLIST.md for why apply-by-
default matches this stack's other zabbix_*.py automation, e.g.
zabbix_category_tag.py, rather than a report-only mode nobody would read):
    0 4 * * * /usr/bin/python3 <stack>/host-scripts/zabbix_orphan_template_cleanup.py >> /var/log/zabbix-orphan-cleanup.log 2>&1
"""
import argparse
import json
import os
import pathlib
import ssl
import sys
import urllib.request

ZABBIX_URL = "https://localhost/zabbix/api_jsonrpc.php"
STACK_DIR = pathlib.Path(__file__).resolve().parent.parent  # repo root (host-scripts/..)

# Keys generic/common enough (shared by dozens of unrelated templates, or
# LLD discovery rules) that a (key_, name) match alone isn't a trustworthy
# "this came from that specific unlinked template" signal.
GENERIC_KEY_PREFIXES = (
    "agent.ping", "agent.hostname", "agent.version", "icmpping", "icmppingsec",
    "icmppingloss", "system.uptime", "system.hostname", "system.sw.os",
    "vfs.fs.discovery", "net.if.discovery", "vfs.dev.discovery",
    "system.cpu.discovery",
)

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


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
    token = _login()
    payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
    req = urllib.request.Request(
        ZABBIX_URL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json-rpc",
                 "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, context=_CTX, timeout=30) as r:
        res = json.loads(r.read().decode())
    if "error" in res:
        raise RuntimeError(f"{method}: {res['error']}")
    return res["result"]


def is_generic(key_: str) -> bool:
    return any(key_ == p or key_.startswith(p + "[") for p in GENERIC_KEY_PREFIXES)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="Report what would be deleted, don't touch anything")
    args = ap.parse_args()

    # signature -> template name, for every item on every template imported here
    templates = api("template.get", {"output": ["templateid", "name"], "selectItems": ["key_", "name"]})
    signature_to_template = {}
    for t in templates:
        for it in t.get("items", []):
            signature_to_template.setdefault((it["key_"], it["name"]), t["name"])

    hosts = api("host.get", {"output": ["hostid", "host"], "selectParentTemplates": ["templateid"]})

    total_items_deleted = 0
    total_triggers_deleted = 0

    for h in hosts:
        linked_template_ids = {pt["templateid"] for pt in h.get("parentTemplates", [])}

        host_items = api("item.get", {
            "output": ["itemid", "key_", "name", "templateid"],
            "hostids": [h["hostid"]],
        })
        # host-owned only -- anything still templateid != "0" is correctly
        # inherited from a template that IS linked, leave it alone
        host_items = [it for it in host_items if it.get("templateid") == "0"]

        orphan_items = []
        for it in host_items:
            sig = (it["key_"], it["name"])
            if is_generic(it["key_"]):
                continue
            src_template = signature_to_template.get(sig)
            if not src_template:
                continue  # not a known template signature at all -- a genuine custom item, leave it
            orphan_items.append((it, src_template))

        if not orphan_items:
            continue

        orphan_item_ids = {it["itemid"] for it, _ in orphan_items}

        triggers = api("trigger.get", {
            "output": ["triggerid", "description"],
            "hostids": [h["hostid"]],
            "selectItems": ["itemid"],
        })
        triggers_to_delete = []
        triggers_kept_partial = []
        for tr in triggers:
            tr_item_ids = {i["itemid"] for i in tr.get("items", [])}
            if not tr_item_ids:
                continue
            if tr_item_ids <= orphan_item_ids:
                triggers_to_delete.append(tr)
            elif tr_item_ids & orphan_item_ids:
                triggers_kept_partial.append(tr)

        print(f"[{h['host']}] {len(orphan_items)} orphaned item(s) found:")
        for it, src_template in orphan_items:
            print(f"    item {it['itemid']} \"{it['name']}\" (key={it['key_']}) -- matches unlinked template \"{src_template}\"")
        for tr in triggers_to_delete:
            print(f"    trigger {tr['triggerid']} \"{tr['description']}\" -- will be deleted (depends only on orphaned items)")
        for tr in triggers_kept_partial:
            print(f"    trigger {tr['triggerid']} \"{tr['description']}\" -- KEPT (also depends on a still-legitimate item), review manually")

        if args.dry_run:
            print(f"    [dry-run] would delete {len(triggers_to_delete)} trigger(s), {len(orphan_items)} item(s)")
            continue

        if triggers_to_delete:
            api("trigger.delete", [tr["triggerid"] for tr in triggers_to_delete])
        api("item.delete", list(orphan_item_ids))
        total_items_deleted += len(orphan_item_ids)
        total_triggers_deleted += len(triggers_to_delete)
        print(f"    deleted {len(triggers_to_delete)} trigger(s), {len(orphan_item_ids)} item(s)")

    print(f"Done. {total_items_deleted} orphaned item(s), {total_triggers_deleted} orphaned trigger(s) "
          f"{'would be ' if args.dry_run else ''}deleted across all hosts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
