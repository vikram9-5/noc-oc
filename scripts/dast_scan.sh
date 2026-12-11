#!/bin/bash
# =============================================================================
# Scheduled DAST of the customer portal with OWASP ZAP (baseline = passive scan:
# spider + passive rules only, no attack payloads, safe for production).
#   sudo scripts/dast_scan.sh            # run now (cron: /etc/cron.d/sysnet-dast)
# Result summary -> /var/log/sysnet-portal/dast-latest.json + dast-history.json,
# shown to admins at the bottom of the portal Dashboard (GET /api/security/dast).
# Full ZAP HTML/JSON reports kept in /var/lib/sysnet-dast/<timestamp>/ (root only, 30 days).
# =============================================================================
set -uo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
STACK="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER_IP="$(grep -m1 '^SERVER_IP=' "$STACK/.env" 2>/dev/null | cut -d= -f2- | tr -d '"\047 ')"
TARGET="${DAST_TARGET:-https://${SERVER_IP:-127.0.0.1}/portal/}"
IMAGE="${DAST_IMAGE:-zaproxy/zap-stable}"
SPIDER_MIN="${DAST_SPIDER_MINUTES:-3}"
OUT=/var/lib/sysnet-dast; PUB=/var/log/sysnet-portal
LOCK=/run/sysnet-dast.lock
exec 9>"$LOCK"; flock -n 9 || { echo "another DAST run is active"; exit 0; }
TS=$(date -u +%Y%m%dT%H%M%SZ); RUN="$OUT/$TS"
mkdir -p "$RUN" "$PUB"; chmod 700 "$OUT"; chmod 777 "$RUN"   # zap container writes as uid 1000
START=$(date -u +%FT%TZ); T0=$(date +%s)
timeout 1800 docker run --rm --network host -v "$RUN":/zap/wrk:rw "$IMAGE" \
  zap-baseline.py -t "$TARGET" -m "$SPIDER_MIN" -T 15 -I -J zap.json -r zap.html > "$RUN/zap.log" 2>&1
RC=$?
chmod 700 "$RUN"; chown -R root:root "$RUN"
IMGID=$(docker image inspect -f '{{.Id}}' "$IMAGE" 2>/dev/null | cut -c8-19)
python3 - "$RUN" "$PUB" "$START" "$(( $(date +%s) - T0 ))" "$RC" "$TARGET" "$IMAGE" "$IMGID" <<'PY'
import json, os, sys, re
run, pub, start, dur, rc, target, image, imgid = sys.argv[1:]
summary = {"tool": "OWASP ZAP", "mode": "baseline (passive, no attack payloads)", "image": image, "image_id": imgid,
           "target": target, "started": start, "duration_s": int(dur), "exit_code": int(rc),
           "counts": {"High": 0, "Medium": 0, "Low": 0, "Informational": 0}, "alerts": [], "ok": False, "error": None}
try:
    d = json.load(open(os.path.join(run, "zap.json")))
    summary["zap_version"] = d.get("@version")
    for site in d.get("site", []):
        for a in site.get("alerts", []):
            risk = a.get("riskdesc", "Informational (Low)").split(" ")[0]
            urls = sorted({i.get("uri", "") for i in a.get("instances", [])})
            summary["counts"][risk] = summary["counts"].get(risk, 0) + 1
            sol = re.sub("<[^>]+>", " ", a.get("solution", "")).strip()
            summary["alerts"].append({"id": a.get("pluginid"), "name": a.get("name"), "risk": risk,
                                      "instances": len(a.get("instances", [])), "urls": urls[:5],
                                      "solution": re.sub(r"\s+", " ", sol)[:240]})
    order = {"High": 0, "Medium": 1, "Low": 2, "Informational": 3}
    summary["alerts"].sort(key=lambda x: (order.get(x["risk"], 9), x["name"]))
    summary["ok"] = True
except Exception as e:
    tail = open(os.path.join(run, "zap.log"), errors="replace").read()[-300:] if os.path.exists(os.path.join(run, "zap.log")) else ""
    summary["error"] = f"scan produced no report ({type(e).__name__}); log tail: {tail}"
def write(path, obj):
    tmp = path + ".tmp"; open(tmp, "w").write(json.dumps(obj, indent=1)); os.chown(tmp, 10001, 0); os.chmod(tmp, 0o640); os.replace(tmp, path)
write(os.path.join(pub, "dast-latest.json"), summary)
hp = os.path.join(pub, "dast-history.json")
try: hist = json.load(open(hp))
except Exception: hist = []
hist.append({"started": start, "ok": summary["ok"], "counts": summary["counts"], "duration_s": summary["duration_s"]})
write(hp, hist[-60:])
print(f"DAST {'OK' if summary['ok'] else 'FAILED'}: {summary['counts']} in {dur}s (zap {summary.get('zap_version')})")
PY
find "$OUT" -mindepth 1 -maxdepth 1 -type d -mtime +30 -exec rm -rf {} + 2>/dev/null
exit 0
