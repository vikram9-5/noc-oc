#!/bin/bash
# =============================================================================
# Wazuh SIEM (single node, 4.14.11) for this stack -- called by install.sh
# (skip with ./install.sh --no-wazuh). Idempotent: existing secrets, certs and
# data are kept; re-running only re-applies the Sysnet overlay and settings.
#
#   1. upstream wazuh-docker v4.14.11 -> $WAZUH_DIR (default /opt/wazuh-poc/wazuh-docker,
#      the path the host-scripts/wazuh_* jobs expect)
#   2. Sysnet overlay from wazuh/stack/: compose (memory limits, 9200/55000 on
#      localhost only, dashboard on <ip>:5443 behind nginx /wazuh/, joins
#      monitoring-net), syslog 514/udp from private ranges, enrollment password,
#      portal_ro indexer user; every password generated here (single-node/.env, 600)
#   3. certificates, vm.max_map_count, docker compose up
#   4. authd enrollment password, read-only API user "portal" for the portal page
#   5. main .env PORTAL_WAZUH_* / WAZUH_*, nginx /wazuh/ target, cron/wazuh.cron
# Usage: scripts/install_wazuh.sh <server-ip>
# =============================================================================
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STACK_DIR="$PWD"
IP="${1:?usage: $0 <server-ip>}"
VER=4.14.11
WAZUH_DIR="${WAZUH_DIR:-/opt/wazuh-poc/wazuh-docker}"
D="$WAZUH_DIR/single-node"
CRED=/root/sysnet-remote-access-credentials.txt
note() { echo "  - $*"; }

# ---------------------------------------------------------------- 1. upstream
if [ ! -d "$D" ]; then
    mkdir -p "$(dirname "$WAZUH_DIR")"
    git clone -q --depth 1 -b "v$VER" https://github.com/wazuh/wazuh-docker.git "$WAZUH_DIR"
    note "wazuh-docker v$VER cloned to $WAZUH_DIR"
fi

# ---------------------------------------------------------------- 2. secrets + overlay
umask 077
touch "$D/.env"; chmod 600 "$D/.env"
wget_() { grep -E "^$1=" "$D/.env" | tail -1 | cut -d= -f2-; }
wset() { if grep -qE "^$1=" "$D/.env"; then sed -i "s|^$1=.*|$1=$2|" "$D/.env"; else echo "$1=$2" >> "$D/.env"; fi; }
# Wazuh API passwords need upper, lower, digit and a symbol
genpw() { echo "$(openssl rand -base64 24 | tr -d '=+/' | cut -c1-20)Aa1."; }
for k in INDEXER_ADMIN_PASSWORD DASHBOARD_KS_PASSWORD WAZUH_API_PASSWORD ENROLL_PASSWORD PORTAL_WAZUH_API_PASSWORD PORTAL_INDEXER_PASSWORD; do
    [ -n "$(wget_ $k)" ] || { wset "$k" "$(genpw)"; note "$k generated"; }
done
wset SERVER_IP "$IP"
set -a; . "$D/.env"; set +a

umask 022
# Overlay (compose/config with passwords) is written ONLY on a fresh install. An existing
# Wazuh keeps its own files: its passwords may differ from single-node/.env.
FIRST=0
docker volume ls --format '{{.Name}}' | grep -q 'wazuh-indexer-data$' || FIRST=1
if [ $FIRST = 1 ]; then
    cp wazuh/stack/docker-compose.yml "$D/docker-compose.yml"
    cp wazuh/stack/config/wazuh_cluster/wazuh_manager.conf "$D/config/wazuh_cluster/wazuh_manager.conf"
    cp wazuh/stack/config/wazuh_dashboard/opensearch_dashboards.yml "$D/config/wazuh_dashboard/opensearch_dashboards.yml"
    python3 - "$D" <<'PY'
import os, sys
d = sys.argv[1]
p = "wazuh/stack/config/wazuh_dashboard/wazuh.yml.template"
open(f"{d}/config/wazuh_dashboard/wazuh.yml", "w").write(open(p).read().replace("__WAZUH_API_PASSWORD__", os.environ["WAZUH_API_PASSWORD"]))
PY
    chmod 600 "$D/config/wazuh_dashboard/wazuh.yml"
else
    note "existing Wazuh found: compose/config left unchanged"
fi

if [ $FIRST = 1 ]; then
    # indexer users: hashes computed by the indexer's own tool; demo users get random passwords
    idx_hash() { docker run --rm --entrypoint bash "wazuh/wazuh-indexer:$VER" -c \
        "export JAVA_HOME=/usr/share/wazuh-indexer/jdk; bash /usr/share/wazuh-indexer/plugins/opensearch-security/tools/hash.sh -p '$1' 2>/dev/null | tail -1"; }
    H_ADMIN=$(idx_hash "$INDEXER_ADMIN_PASSWORD"); H_KS=$(idx_hash "$DASHBOARD_KS_PASSWORD"); H_RO=$(idx_hash "$PORTAL_INDEXER_PASSWORD"); H_RND=$(idx_hash "$(genpw)")
    sed -e "s|__HASH_ADMIN__|$H_ADMIN|" -e "s|__HASH_KIBANASERVER__|$H_KS|" -e "s|__HASH_PORTAL_RO__|$H_RO|" -e "s|__HASH_DISABLED__|$H_RND|g" \
        wazuh/stack/config/wazuh_indexer/internal_users.yml.template > "$D/config/wazuh_indexer/internal_users.yml"
    note "indexer users rendered (demo users get random passwords)"
fi

# ---------------------------------------------------------------- 3. certs, kernel, start
if [ ! -f "$D/config/wazuh_indexer_ssl_certs/root-ca.pem" ]; then
    (cd "$D" && docker compose -f generate-indexer-certs.yml run --rm generator >/dev/null 2>&1)
    note "certificates generated"
fi
sysctl -qw vm.max_map_count=262144
echo "vm.max_map_count=262144" > /etc/sysctl.d/99-wazuh.conf
docker network inspect monitoring-net >/dev/null 2>&1 || { echo "  ! monitoring-net missing: start the main stack first"; exit 1; }
(cd "$D" && docker compose up -d >/dev/null)
note "wazuh manager/indexer/dashboard started"

# API steps only on a fresh install (existing Wazuh already has enrollment + portal user)
if [ $FIRST = 1 ]; then
API="https://127.0.0.1:55000"
TOKEN=""
for i in $(seq 1 60); do
    TOKEN=$(curl -sk -u "wazuh-wui:$WAZUH_API_PASSWORD" -X POST "$API/security/user/authenticate?raw=true" 2>/dev/null || true)
    [[ "$TOKEN" == ey* ]] && break; TOKEN=""; sleep 10
done
[ -n "$TOKEN" ] || { echo "  ! Wazuh API not answering after 10 min -- check: cd $D && docker compose logs"; exit 1; }
MGR=$(cd "$D" && docker compose ps -q wazuh.manager)

# ---------------------------------------------------------------- 4. enrollment password, portal API user
if ! docker exec "$MGR" sh -c 'test -s /var/ossec/etc/authd.pass'; then
    docker exec -e P="$ENROLL_PASSWORD" "$MGR" sh -c 'printf "%s\n" "$P" > /var/ossec/etc/authd.pass; chown root:wazuh /var/ossec/etc/authd.pass; chmod 640 /var/ossec/etc/authd.pass; /var/ossec/bin/wazuh-control restart >/dev/null'
    note "agent enrollment password set"
    sleep 20
    TOKEN=$(curl -sk -u "wazuh-wui:$WAZUH_API_PASSWORD" -X POST "$API/security/user/authenticate?raw=true")
fi
H="Authorization: Bearer $TOKEN"
if ! curl -sk -H "$H" "$API/security/users" | grep -q '"username": *"portal"'; then
    curl -sk -H "$H" -H 'Content-Type: application/json' -X POST "$API/security/users" \
        -d "{\"username\":\"portal\",\"password\":\"$PORTAL_WAZUH_API_PASSWORD\"}" >/dev/null
    UID_=$(curl -sk -H "$H" "$API/security/users?search=portal" | python3 -c "import json,sys;print([u['id'] for u in json.load(sys.stdin)['data']['affected_items'] if u['username']=='portal'][0])")
    RID=$(curl -sk -H "$H" "$API/security/roles" | python3 -c "import json,sys;print([r['id'] for r in json.load(sys.stdin)['data']['affected_items'] if r['name']=='readonly'][0])")
    curl -sk -H "$H" -X POST "$API/security/users/$UID_/roles?role_ids=$RID" >/dev/null
    note "read-only API user 'portal' created"
fi

fi

# ---------------------------------------------------------------- 5. main stack wiring
envset() { if grep -qE "^$1=.+" .env; then [ $FIRST = 1 ] && sed -i "s|^$1=.*|$1=$2|" .env || true; elif grep -qE "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi; }
envset PORTAL_WAZUH_API_USER portal
envset PORTAL_WAZUH_API_PASSWORD "$PORTAL_WAZUH_API_PASSWORD"
envset PORTAL_WAZUH_INDEXER_USER portal_ro
envset PORTAL_WAZUH_INDEXER_PASSWORD "$PORTAL_INDEXER_PASSWORD"
envset WAZUH_MANAGER_ADDRESS "$IP"
envset WAZUH_ENROLL_PASSWORD "$ENROLL_PASSWORD"
sed -i -E "s#proxy_pass https://[0-9.]+:5443;#proxy_pass https://$IP:5443;#" nginx/nginx.conf
docker exec nginx-proxy nginx -t >/dev/null 2>&1 && docker exec nginx-proxy nginx -s reload >/dev/null
docker compose up -d --no-deps customer-portal-api >/dev/null
mkdir -p /opt/wazuh-poc/custom-rules && cp wazuh/custom-rules/*.xml /opt/wazuh-poc/custom-rules/
sed "s|@STACK_DIR@|$STACK_DIR|g" cron/wazuh.cron > /etc/cron.d/sysnet-wazuh && chmod 644 /etc/cron.d/sysnet-wazuh
grep -q "Wazuh dashboard" "$CRED" 2>/dev/null || \
    printf 'Wazuh dashboard https://%s/wazuh/   admin / %s   (agents enroll with password in %s/.env ENROLL_PASSWORD)\n' "$IP" "$INDEXER_ADMIN_PASSWORD" "$D" >> "$CRED"
note "portal Wazuh page, nginx /wazuh/ and cron/wazuh.cron wired (dashboard login in $CRED)"
