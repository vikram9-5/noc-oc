#!/bin/bash
# =============================================================================
# Daily container + configuration scan with Trivy (read-only).
#   sudo scripts/trivy_scan.sh          # run now (cron: /etc/cron.d/sysnet-trivy)
# 1) every image used by a RUNNING container: OS + library CVEs (CRITICAL/HIGH/MEDIUM)
# 2) the stack source (Dockerfiles, compose, lockfiles): misconfig + dependency CVEs
#    (secrets dirs, TLS keys, .env and backups are excluded)
# Summary -> /var/log/sysnet-portal/trivy-latest.json + trivy-history.json, shown to
# admins on the portal Dashboard next to the DAST card. Raw JSON: /var/lib/sysnet-trivy (30 days).
# =============================================================================
set -uo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
STACK="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="${TRIVY_IMAGE:-aquasec/trivy}"
OUT=/var/lib/sysnet-trivy; PUB=/var/log/sysnet-portal
exec 9>/run/sysnet-trivy.lock; flock -n 9 || { echo "another Trivy run is active"; exit 0; }
TS=$(date -u +%Y%m%dT%H%M%SZ); RUN="$OUT/$TS"; mkdir -p "$RUN" "$PUB"; chmod 700 "$OUT"
START=$(date -u +%FT%TZ); T0=$(date +%s)
TRIVY() { docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache -v "$RUN":/out "$IMAGE" "$@"; }
# refresh the vulnerability DB once, then scan offline from the cache
TRIVY image --download-db-only --quiet >"$RUN/db.log" 2>&1
docker ps --format '{{.Image}}' | sort -u > "$RUN/images.txt"
i=0
while read -r img; do
  i=$((i+1))
  timeout 900 docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache -v "$RUN":/out "$IMAGE" \
    image --quiet --skip-db-update --scanners vuln --severity CRITICAL,HIGH,MEDIUM --format json -o "/out/img-$i.json" "$img" >>"$RUN/scan.log" 2>&1 \
    || echo "$img" >> "$RUN/failed.txt"
  echo "$i $img" >> "$RUN/index.txt"
done < "$RUN/images.txt"
# source / config scan on a sanitised copy (never mounts secrets)
SRC=$(mktemp -d); tar -C "$STACK" --exclude=node_modules --exclude='*.bak*' --exclude=secrets --exclude=ssl --exclude='.htpasswd*' \
  --exclude=.env --exclude='*.key' --exclude='*.pem' --exclude=data --exclude=meshcentral --exclude=backups -cf - customer-portal scripts nginx wazuh docker-compose.yml install.sh 2>/dev/null | tar -xf - -C "$SRC"
docker run --rm -v trivy-cache:/root/.cache -v "$SRC":/src:ro -v "$RUN":/out "$IMAGE" fs --quiet --skip-db-update \
  --scanners vuln,misconfig --severity CRITICAL,HIGH,MEDIUM --format json -o /out/fs.json /src >>"$RUN/scan.log" 2>&1
rm -rf "$SRC"
python3 - "$RUN" "$PUB" "$START" "$(( $(date +%s) - T0 ))" "$IMAGE" <<'PY'
import json, os, sys, glob, collections
run, pub, start, dur, image = sys.argv[1:]
idx = dict(l.strip().split(" ", 1) for l in open(os.path.join(run, "index.txt")) if l.strip()) if os.path.exists(os.path.join(run, "index.txt")) else {}
failed = [l.strip() for l in open(os.path.join(run, "failed.txt"))] if os.path.exists(os.path.join(run, "failed.txt")) else []
SEV = ("CRITICAL", "HIGH", "MEDIUM")
images, tot, totfix = [], collections.Counter(), collections.Counter()
ver = None
for n, name in idx.items():
    p = os.path.join(run, f"img-{n}.json")
    if not os.path.exists(p):
        continue
    d = json.load(open(p)); ver = ver or d.get("Trivy", {}).get("Version")
    c, fx, top = collections.Counter(), collections.Counter(), {}
    for r in d.get("Results", []):
        for v in r.get("Vulnerabilities") or []:
            s = v["Severity"]; c[s] += 1
            if v.get("FixedVersion"):
                fx[s] += 1
                if s in ("CRITICAL", "HIGH"):
                    k = (v["PkgName"], v["InstalledVersion"])
                    t = top.setdefault(k, {"pkg": v["PkgName"], "installed": v["InstalledVersion"], "fixed": v["FixedVersion"], "severity": s, "cves": []})
                    if s == "CRITICAL": t["severity"] = s
                    if len(t["cves"]) < 3: t["cves"].append(v["VulnerabilityID"])
    os_ = d.get("Metadata", {}).get("OS", {}) or {}
    images.append({"image": name, "os": f'{os_.get("Family","")} {os_.get("Name","")}'.strip(), "eol": bool(os_.get("EOSL")),
                   "counts": {s: c[s] for s in SEV}, "fixable": {s: fx[s] for s in SEV},
                   "top_fixable": sorted(top.values(), key=lambda t: (t["severity"] != "CRITICAL", t["pkg"]))[:12]})
    tot.update(c); totfix.update(fx)
images.sort(key=lambda x: (-x["counts"]["CRITICAL"], -x["fixable"]["HIGH"], -x["counts"]["HIGH"], x["image"]))
cfg = {"misconfig": collections.Counter(), "deps": collections.Counter(), "items": []}
fp = os.path.join(run, "fs.json")
if os.path.exists(fp):
    d = json.load(open(fp))
    for r in d.get("Results", []):
        for m in r.get("Misconfigurations") or []:
            if m.get("Status") == "FAIL":
                cfg["misconfig"][m["Severity"]] += 1
                cfg["items"].append({"kind": "config", "severity": m["Severity"], "target": r["Target"], "id": m["ID"], "title": m["Title"][:90]})
        for v in r.get("Vulnerabilities") or []:
            cfg["deps"][v["Severity"]] += 1
            cfg["items"].append({"kind": "dependency", "severity": v["Severity"], "target": r["Target"], "id": v["VulnerabilityID"],
                                 "title": f'{v["PkgName"]} {v["InstalledVersion"]} -> {v.get("FixedVersion") or "no fix"}'})
order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}
cfg["items"].sort(key=lambda x: (order.get(x["severity"], 9), x["kind"], x["target"]))
summary = {"tool": "Trivy", "trivy_version": ver, "image": image, "started": start, "duration_s": int(dur),
           "ok": bool(images), "error": None if images else "no image could be scanned (see /var/lib/sysnet-trivy)",
           "images_scanned": len(images), "images_failed": failed,
           "totals": {s: tot[s] for s in SEV}, "fixable": {s: totfix[s] for s in SEV}, "images": images,
           "source": {"misconfig": {s: cfg["misconfig"][s] for s in SEV}, "dependencies": {s: cfg["deps"][s] for s in SEV}, "items": cfg["items"][:40]}}
def write(path, obj):
    tmp = path + ".tmp"; open(tmp, "w").write(json.dumps(obj, indent=1)); os.chown(tmp, 10001, 0); os.chmod(tmp, 0o640); os.replace(tmp, path)
write(os.path.join(pub, "trivy-latest.json"), summary)
hp = os.path.join(pub, "trivy-history.json")
try: hist = json.load(open(hp))
except Exception: hist = []
hist.append({"started": start, "ok": summary["ok"], "totals": summary["totals"], "fixable": summary["fixable"], "images": len(images)})
write(hp, hist[-60:])
print(f"TRIVY {'OK' if summary['ok'] else 'FAILED'}: {len(images)} images, totals {summary['totals']}, fixable {summary['fixable']}, "
      f"source misconfig {summary['source']['misconfig']} deps {summary['source']['dependencies']}, {dur}s, failed {failed}")
PY
find "$OUT" -mindepth 1 -maxdepth 1 -type d -mtime +30 -exec rm -rf {} + 2>/dev/null
exit 0
