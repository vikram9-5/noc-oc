#!/usr/bin/env python3
"""
Wazuh SIEM health -> Zabbix (M5 from the customer audit, 2026-12-08).
Runs every 2 min from root cron. Collects read-only health facts and pushes
them to trapper items on Zabbix host "wazuh-siem" (zabbix_sender protocol).
No credentials used: indexer is queried with the admin client cert inside the
indexer container; everything else is docker/ss/file mtimes.

Run: python3 wazuh_zabbix_health.py [--print]   (--print = show, don't send)
"""
import json, os, socket, struct, subprocess, sys, time, glob

ZBX_SERVER = ("127.0.0.1", 10051)
HOST = "wazuh-siem"
IDX = "wazuh-wazuh.indexer-1"
MGR = "wazuh-wazuh.manager-1"
CERTS = "/usr/share/wazuh-indexer/config/certs/"
BACKUP_DIR = "/home/rajeev/zabbix-stack/backups/wazuh"
NOTIFIER_STATE = "/var/lib/wazuh-alerter/state.json"
FW1 = "172.16.21.1"


def sh(cmd, timeout=30):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout


def idx(path, body=None):
    cmd = ["docker", "exec", IDX, "curl", "-sS", "--cacert", CERTS + "root-ca.pem",
           "--cert", CERTS + "admin.pem", "--key", CERTS + "admin-key.pem",
           "--resolve", "wazuh.indexer:9200:127.0.0.1", "https://wazuh.indexer:9200" + path]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    rc, out = sh(cmd)
    if rc != 0:
        raise RuntimeError("indexer query failed")
    return json.loads(out)


def collect():
    m = {}
    rc, out = sh(["docker", "ps", "--format", "{{.Names}}"])
    running = set(out.split())
    for c in ("manager", "indexer", "dashboard"):
        m[f"wazuh.container[{c}]"] = int(f"wazuh-wazuh.{c}-1" in running)
    _, tcp = sh(["ss", "-lntH"])
    _, udp = sh(["ss", "-lnuH"])

    def listening(txt, port):
        return int(any(len(l.split()) > 3 and l.split()[3].endswith(f":{port}") for l in txt.splitlines()))
    for p in (1514, 1515, 55000):
        m[f"wazuh.port[{p}]"] = listening(tcp, p)
    m["wazuh.port[514udp]"] = listening(udp, 514)
    try:
        _, a = sh(["docker", "exec", MGR, "cat", "/var/ossec/var/run/wazuh-analysisd.state",
                   "/var/ossec/var/run/wazuh-remoted.state"])
        kv = dict(l.split("=", 1) for l in a.splitlines() if "=" in l and not l.startswith("#"))
        m["wazuh.analysisd.dropped"] = int(kv["events_dropped"].strip("'"))
        m["wazuh.remoted.discarded"] = int(kv["discarded_count"].strip("'"))
    except Exception:
        pass
    try:
        h = idx("/_cluster/health?filter_path=status")["status"]
        m["wazuh.indexer.health"] = {"green": 0, "yellow": 1, "red": 2}.get(h, 2)
    except Exception:
        m["wazuh.indexer.health"] = 2
    try:
        r = idx("/wazuh-alerts-*/_search", {"size": 0, "aggs": {"m": {"max": {"field": "timestamp"}}}})
        last = r["aggregations"]["m"]["value"] or 0
        m["wazuh.alerts.last_age"] = int(time.time() - last / 1000)
        r = idx("/wazuh-alerts-*/_count", {"query": {"bool": {"filter": [
            {"term": {"location": FW1}}, {"range": {"timestamp": {"gte": "now-1h"}}}]}}})
        m["wazuh.fw1.alerts_1h"] = r["count"]
    except Exception:
        pass
    files = glob.glob(os.path.join(BACKUP_DIR, "wazuh-*.tgz"))
    m["wazuh.backup.age_h"] = round((time.time() - max(map(os.path.getmtime, files))) / 3600, 1) if files else 9999
    m["wazuh.notifier.age_s"] = int(time.time() - os.path.getmtime(NOTIFIER_STATE)) if os.path.exists(NOTIFIER_STATE) else 999999
    o = "/var/lib/wazuh-backup/offhost_last_ok"
    m["wazuh.backup.offhost_age_h"] = round((time.time() - int(open(o).read().strip())) / 3600, 1) if os.path.exists(o) else 9999
    m["wazuh.collector.heartbeat"] = 1
    return m


def send(metrics):
    data = {"request": "sender data",
            "data": [{"host": HOST, "key": k, "value": str(v)} for k, v in metrics.items()]}
    payload = json.dumps(data).encode()
    pkt = b"ZBXD\x01" + struct.pack("<Q", len(payload)) + payload
    with socket.create_connection(ZBX_SERVER, timeout=10) as s:
        s.sendall(pkt)
        resp = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            resp += chunk
    return json.loads(resp[13:].decode())


if __name__ == "__main__":
    met = collect()
    if "--print" in sys.argv:
        print(json.dumps(met, indent=1))
        sys.exit(0)
    res = send(met)
    print(time.strftime("%F %T"), res.get("info"))
    sys.exit(0 if res.get("response") == "success" else 1)
