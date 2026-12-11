#!/bin/bash
# =============================================================================
# Rotate the portal -> Sysnet Central (MeshCentral) automation token.
#   sudo scripts/rotate_mesh_token.sh            # expiry from MESH_TOKEN_EXPIRE_MINUTES (default 90 days)
# New token -> secrets/mesh-portal-token.json (root, 600); every older token of the
# portal-automation account is deleted. The portal reads the file on each call (no restart).
# Needs the account password + TOTP secret from /root/mesh-portal-automation.json and
# /root/meshcentral-admin.txt (written by bootstrap_remote_access.sh).
# =============================================================================
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ -f .env ] && { set -a; . ./.env; set +a; }
EXP="${MESH_TOKEN_EXPIRE_MINUTES:-129600}"
TOK=secrets/mesh-portal-token.json
OTP=$(python3 -c 'import json;print(json.load(open("/root/mesh-portal-automation.json"))["otpsecret"])')
PW=$(grep -i '^portal-automation password:' /root/meshcentral-admin.txt | head -1 | sed 's/^[^:]*:[[:space:]]*//')
[ -n "$OTP" ] && [ -n "$PW" ] || { echo "service account secrets not found"; exit 1; }
cp -p "$TOK" "/root/mesh-portal-token.json.bak-$(date +%F-%H%M%S)"
docker cp scripts/mesh_rotate_token.js meshcentral:/tmp/mrt.js
TMP=$(mktemp); chmod 600 "$TMP"
if ! docker exec -e MU=portal-automation -e MP="$PW" -e MOTP="$OTP" -e EXPIRE="$EXP" meshcentral node /tmp/mrt.js > "$TMP"; then
    docker exec meshcentral rm -f /tmp/mrt.js; rm -f "$TMP"; echo "rotation FAILED; old token unchanged"; exit 1
fi
docker exec meshcentral rm -f /tmp/mrt.js
python3 - "$TMP" "$TOK" <<'PY'
import json, os, sys
d = json.load(open(sys.argv[1]))
# rewrite IN PLACE (same inode): the file is bind-mounted into customer-portal-api as a single file,
# so replacing it with a new file would leave the container reading the old (now deleted) token
fd = os.open(sys.argv[2], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, json.dumps({"tokenUser": d["tokenUser"], "tokenPass": d["tokenPass"]}).encode()); os.close(fd)
# keep the root-only service-account file in step (it also held the old token)
p = "/root/mesh-portal-automation.json"; a = json.load(open(p)); a["tokenUser"], a["tokenPass"] = d["tokenUser"], d["tokenPass"]
fd = os.open(p + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600); os.write(fd, json.dumps(a).encode()); os.close(fd); os.replace(p + ".new", p)
print(f"new token '{d['name']}' valid {d['expire_minutes'] // 1440} days; old tokens removed: {d['removed_old']}")
PY
rm -f "$TMP"
