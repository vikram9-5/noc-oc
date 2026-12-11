#!/usr/bin/env bash
# =============================================================================
#  ONE-CLICK DEPLOY -- Zabbix + GLPI + Grafana/VictoriaMetrics + Customer Portal
#
#    git clone <repo> zabbix-stack && cd zabbix-stack
#    sudo ./install.sh --dry-run       # show what would happen, change nothing
#    sudo ./install.sh                 # deploy (this host's IP is detected)
#    sudo ./install.sh --ip 10.1.2.3   # deploy with an explicit IP
#
#  Safe to re-run: every step checks what is already done and only does the
#  rest (passwords already set, tokens that still work and an existing CA
#  certificate are left alone).
#
#  Options:
#    --ip <addr>       IP/hostname users reach this server on (default: detected)
#    --dry-run         print the plan and every check, make no changes
#    --skip-llm        don't pull the Ollama models (~2.2 GB)
#    --no-host-agent   don't install zabbix-agent2 on this VM
#    --no-cron         don't install /etc/cron.d/zabbix-stack
#    --no-wazuh        don't install the Wazuh SIEM (manager/indexer/dashboard)
# =============================================================================
set -Eeuo pipefail

STACK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$STACK_DIR"

IP_ARG="" DRY_RUN=0 SKIP_LLM=0 NO_HOST_AGENT=0 NO_CRON=0 NO_WAZUH=0
while [ $# -gt 0 ]; do
    case "$1" in
        --ip) IP_ARG="${2:?--ip needs a value}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        --skip-llm) SKIP_LLM=1; shift ;;
        --no-host-agent) NO_HOST_AGENT=1; shift ;;
        --no-cron) NO_CRON=1; shift ;;
        --no-wazuh) NO_WAZUH=1; shift ;;
        -h|--help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown option: $1 (see --help)"; exit 2 ;;
    esac
done

# ── output helpers ───────────────────────────────────────────────────────────
if [ -t 1 ]; then B=$'\e[1m' G=$'\e[32m' Y=$'\e[33m' R=$'\e[31m' N=$'\e[0m'; else B="" G="" Y="" R="" N=""; fi
STEP=0
step() { STEP=$((STEP + 1)); echo; echo "${B}[$STEP] $*${N}"; }
ok()   { echo "  ${G}✓${N} $*"; }
warn() { echo "  ${Y}!${N} $*"; WARNINGS+=("$*"); }
die()  { echo "  ${R}✗ $*${N}"; exit 1; }
plan() { echo "  ${Y}[dry-run]${N} would $*"; }
WARNINGS=()
trap 'echo "${R}install.sh failed at line $LINENO (step $STEP). Fix the error above and re-run -- finished steps are skipped.${N}"' ERR

# ── .env helpers ─────────────────────────────────────────────────────────────
env_get() { [ -f .env ] && grep -E "^$1=" .env | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' || true; }
env_set() {
    if grep -qE "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi
}
# Parse .env instead of `source`-ing it: values like TEAMS_WEBHOOK_URL contain
# '&', which bash ran as background jobs and truncated the value.
load_env() {
    local line k v
    while IFS= read -r line || [ -n "$line" ]; do
        [[ "$line" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]] || continue
        k=${line%%=*} v=${line#*=}
        if [[ "$v" =~ ^\"(.*)\"$ ]] || [[ "$v" =~ ^\'(.*)\'$ ]]; then v=${BASH_REMATCH[1]}; fi
        export "$k=$v"
    done < .env
}

detect_ip() {
    local ip
    ip=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") print $(i + 1)}' | head -1)
    [ -n "$ip" ] || ip=$(hostname -I 2>/dev/null | awk '{print $1}')
    echo "$ip"
}
is_local_ip() { hostname -I 2>/dev/null | tr ' ' '\n' | grep -qxF "$1"; }

COMPOSE="docker compose"
wait_healthy() {
    local name="$1" max="${2:-300}" waited=0 status
    while [ "$waited" -lt "$max" ]; do
        status=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$name" 2>/dev/null || echo missing)
        case "$status" in healthy|running) ok "$name: $status"; return 0 ;; esac
        sleep 5; waited=$((waited + 5))
    done
    warn "$name not healthy after ${max}s (status: $status) -- check: docker logs $name"
}

glpi_sql() { docker exec -i glpi-mariadb mysql -uglpi -p"$GLPI_DB_PASSWORD" glpi -N -e "$1" 2>/dev/null; }
glpi_api_ok() {
    [ -n "${GLPI_APP_TOKEN:-}" ] && [ -n "${GLPI_USER_TOKEN:-}" ] || return 1
    [ "$(docker exec glpi curl -s -o /dev/null -w '%{http_code}' \
        -H "App-Token: $GLPI_APP_TOKEN" -H "Authorization: user_token $GLPI_USER_TOKEN" \
        http://localhost/apirest.php/initSession 2>/dev/null)" = "200" ]
}

echo "${B}============================================================${N}"
echo "${B}  ZABBIX STACK -- ONE-CLICK DEPLOY $([ $DRY_RUN = 1 ] && echo '(DRY RUN: no changes)')${N}"
echo "${B}  $(date)  ·  $STACK_DIR${N}"
echo "${B}============================================================${N}"

# =============================================================================
step "Pre-flight checks"
# =============================================================================
[ "$EUID" -eq 0 ] || die "run as root: sudo ./install.sh"
for bin in curl openssl python3 ip; do
    command -v "$bin" >/dev/null || die "'$bin' is not installed (apt-get install -y curl openssl python3 iproute2)"
done
ok "curl, openssl, python3, ip present"

if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
    ok "docker $(docker --version | awk '{print $3}' | tr -d ,) + compose $(docker compose version --short)"
elif [ $DRY_RUN = 1 ]; then
    plan "install Docker + compose plugin (./install_docker.sh)"
else
    echo "  Docker / compose plugin missing -- installing..."
    bash ./install_docker.sh
    docker compose version >/dev/null 2>&1 || die "docker compose still not available after install_docker.sh"
    ok "docker installed"
fi

MEM_GB=$(awk '/MemTotal/ {printf "%d", $2 / 1024 / 1024}' /proc/meminfo)
DISK_GB=$(df -BG --output=avail "$STACK_DIR" | tail -1 | tr -dc 0-9)
[ "$MEM_GB" -ge 7 ] && ok "RAM ${MEM_GB} GB" || warn "RAM ${MEM_GB} GB -- 8 GB+ recommended (16 GB with the AI assistant)"
[ "$DISK_GB" -ge 40 ] && ok "free disk ${DISK_GB} GB" || warn "free disk ${DISK_GB} GB -- 40 GB+ recommended"

for port in 80 443 10051; do
    holder=$(ss -ltnpH "sport = :$port" 2>/dev/null | grep -oE 'users:\(\("[^"]+' | head -1 | cut -d'"' -f2 || true)
    if [ -z "$holder" ]; then ok "port $port free"
    elif [[ "$holder" == docker-proxy ]]; then ok "port $port held by docker (this stack)"
    else die "port $port is used by '$holder' -- stop it first (this stack needs 80, 443, 10051)"; fi
done

# =============================================================================
step "Environment (.env) and server IP"
# =============================================================================
DETECTED_IP=$(detect_ip)
[ -n "$DETECTED_IP" ] || [ -n "$IP_ARG" ] || die "could not detect this host's IP -- pass --ip <addr>"
CURRENT_IP=$(env_get SERVER_IP)

if [ -n "$IP_ARG" ]; then TARGET_IP="$IP_ARG"; WHY="from --ip"
elif [ -z "$CURRENT_IP" ]; then TARGET_IP="$DETECTED_IP"; WHY="detected"
elif is_local_ip "$CURRENT_IP"; then TARGET_IP="$CURRENT_IP"; WHY="already in .env, belongs to this host"
else TARGET_IP="$DETECTED_IP"; WHY="detected -- .env had $CURRENT_IP, which is not an IP of this host"
fi

# Cloud VMs (Azure/AWS/GCP) only see their private IP; users come in on the
# NAT'd public one. Say so instead of silently picking the private address.
if [ -z "$IP_ARG" ] && [[ "$TARGET_IP" =~ ^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.) ]]; then
    PUBLIC_IP=$(curl -s -m 5 https://ifconfig.me 2>/dev/null | grep -oE '^[0-9.]+$' || true)
    if [ -n "$PUBLIC_IP" ] && [ "$PUBLIC_IP" != "$TARGET_IP" ]; then
        warn "using private IP $TARGET_IP; this host's public IP is $PUBLIC_IP -- if users reach it on that, re-run: sudo ./install.sh --ip $PUBLIC_IP"
    fi
fi

if [ $DRY_RUN = 1 ]; then
    [ -f .env ] && load_env
    [ -f .env ] || plan "create .env from .env.example"
    plan "set SERVER_IP=$TARGET_IP ($WHY)"
    if [ -f .env ]; then
        blank=$(for k in ZABBIX_DB_PASSWORD GLPI_DB_PASSWORD GLPI_DB_ROOT_PASSWORD GRAFANA_ADMIN_PASSWORD VM_DELETE_AUTH_KEY \
                         PORTAL_SECRET_KEY PORTAL_ADMIN_PASSWORD RAG_DB_PASSWORD VM_HTTP_PASSWORD ZABBIX_PASSWORD GLPI_PASSWORD; do
                    v=$(env_get $k); case "$v" in ""|zabbix|glpi|admin|zabbix_password|glpi_password|glpi_root_password|change_me*|change-me*) echo -n "$k ";; esac
                done)
        [ -n "$blank" ] && plan "generate random values for: $blank" || ok "all secrets already set"
    else
        plan "generate random values for every password / secret key"
    fi
else
    if [ ! -f .env ]; then cp .env.example .env; ok "created .env from .env.example"; fi
    chmod 600 .env
    env_set SERVER_IP "$TARGET_IP"
    ok "SERVER_IP=$TARGET_IP ($WHY)"
    bash ./generate_secrets.sh | grep -E 'generated new value' | sed 's/^ *- /  ✓ /' || true
    ok "secrets in .env complete"
    load_env
fi
SERVER_IP="$TARGET_IP"

# docker refuses to start a container whose cpus: limit is above the host's
# CPU count (ollama defaults to 6, postgres to 3) -- cap them on small hosts.
NPROC=$(nproc)
for cap in POSTGRES_CPUS:3.0 ZABBIX_SERVER_CPUS:2.0 OLLAMA_CPUS:6; do
    var="${cap%%:*}" def="${cap##*:}"
    [ -n "$(env_get "$var")" ] && continue
    if awk -v d="$def" -v n="$NPROC" 'BEGIN { exit !(d > n) }'; then
        if [ $DRY_RUN = 1 ]; then plan "set $var=$NPROC in .env (default $def > $NPROC CPUs)"
        else env_set "$var" "$NPROC"; ok "$var=$NPROC (host has $NPROC CPUs, default was $def)"; fi
    fi
done
if [ "$MEM_GB" -lt 12 ] && [ -z "$(env_get OLLAMA_MEM_LIMIT)" ]; then
    if [ $DRY_RUN = 1 ]; then plan "set OLLAMA_MEM_LIMIT=3g in .env (host has ${MEM_GB} GB RAM)"
    else env_set OLLAMA_MEM_LIMIT 3g; ok "OLLAMA_MEM_LIMIT=3g (host has ${MEM_GB} GB RAM)"; fi
fi

# =============================================================================
step "TLS certificate and VictoriaMetrics UI login"
# =============================================================================
CRT=nginx/ssl/server.crt KEY=nginx/ssl/server.key
SAN_KIND=$([[ "$SERVER_IP" =~ ^[0-9.]+$ ]] && echo IP || echo DNS)
need_cert=0 reason=""
if [ ! -s "$CRT" ] || [ ! -s "$KEY" ]; then need_cert=1 reason="none yet"
else
    subj=$(openssl x509 -in "$CRT" -noout -subject -nameopt RFC2253 2>/dev/null)
    issuer=$(openssl x509 -in "$CRT" -noout -issuer -nameopt RFC2253 2>/dev/null)
    if [ "${subj#subject=}" = "${issuer#issuer=}" ] && \
       ! openssl x509 -in "$CRT" -noout -ext subjectAltName 2>/dev/null | grep -q "$SAN_KIND Address:$SERVER_IP\|$SAN_KIND:$SERVER_IP"; then
        need_cert=1 reason="self-signed for another address (${subj#subject=})"
    fi
fi
if [ $need_cert = 0 ]; then ok "certificate already valid for $SERVER_IP (kept)"
elif [ $DRY_RUN = 1 ]; then plan "create a self-signed certificate for $SAN_KIND:$SERVER_IP ($reason)"
else
    mkdir -p nginx/ssl
    openssl req -x509 -nodes -newkey rsa:2048 -days 825 -keyout "$KEY" -out "$CRT" \
        -subj "/CN=$SERVER_IP/O=Zabbix Stack" -addext "subjectAltName=$SAN_KIND:$SERVER_IP" >/dev/null 2>&1
    chmod 600 "$KEY"
    ok "self-signed certificate created for $SAN_KIND:$SERVER_IP ($reason)"
    docker ps --format '{{.Names}}' | grep -qx nginx-proxy && docker exec nginx-proxy nginx -s reload >/dev/null 2>&1 || true
fi

if [ -s nginx/.htpasswd-vm ] && ! grep -q '^# PLACEHOLDER' nginx/.htpasswd-vm; then
    ok "nginx/.htpasswd-vm exists (kept)"
elif [ $DRY_RUN = 1 ]; then plan "write nginx/.htpasswd-vm for user ${VM_HTTP_USER:-vmadmin}"
else
    VM_HTTP_PASSWORD="$VM_HTTP_PASSWORD" bash nginx/generate_vm_htpasswd.sh "${VM_HTTP_USER:-vmadmin}" >/dev/null
    ok "nginx/.htpasswd-vm written (user ${VM_HTTP_USER:-vmadmin}, password = VM_HTTP_PASSWORD in .env)"
fi

# Admin UIs (/zabbix /grafana /glpi /vm) only from ADMIN_ALLOW_CIDRS; the
# customer portal stays public. The 2026-10-15 compromise came straight from
# the internet into /zabbix.
ALLOW="$(env_get ADMIN_ALLOW_CIDRS | tr -d "'")"
if [ $DRY_RUN = 1 ]; then plan "write nginx/admin-allow.conf: admin UIs reachable only from ${ALLOW:-private ranges (default)}"
else
    bash nginx/generate_admin_allow.sh >/dev/null && ok "admin UIs limited to: ${ALLOW:-10/8 172.16/12 192.168/16 (default)}"
    docker ps --format '{{.Names}}' | grep -qx nginx-proxy && docker exec nginx-proxy nginx -s reload >/dev/null 2>&1 || true
fi
[[ " $ALLOW " =~ " 0.0.0.0/0 " ]] && warn "ADMIN_ALLOW_CIDRS contains 0.0.0.0/0 -- Zabbix/Grafana/GLPI admin UIs are open to the whole internet"
# Wazuh dashboard is published on ${SERVER_IP}:5443 (scripts/install_wazuh.sh): point the /wazuh/ proxy at this host
if [ $DRY_RUN = 1 ]; then plan "point nginx /wazuh/ proxy at https://$SERVER_IP:5443"
else sed -i -E "s#proxy_pass https://[^/;]+:5443;#proxy_pass https://$SERVER_IP:5443;#" nginx/nginx.conf; fi
# nginx config was world-writable (666/777): anyone on the host could rewrite the proxy
[ $DRY_RUN = 1 ] || { chmod 755 nginx nginx/ssl; chmod 644 nginx/nginx.conf nginx/ssl/server.crt; chmod 600 nginx/ssl/server.key; }
# customer-portal-api runs as uid 10001 (non-root): give it its log dir and mesh token file
[ $DRY_RUN = 1 ] || { mkdir -p /var/log/sysnet-portal && chown 10001 /var/log/sysnet-portal; [ -f secrets/mesh-portal-token.json ] && chown 10001 secrets/mesh-portal-token.json; true; }
# htpasswd: readable by the nginx worker (uid/gid 101 in nginx:alpine) only, not world-readable
[ $DRY_RUN = 1 ] || { [ -f nginx/.htpasswd-vm ] && chgrp 101 nginx/.htpasswd-vm && chmod 640 nginx/.htpasswd-vm; }

# =============================================================================
step "Remote access + Patch & Scripts prerequisites"
# =============================================================================
if [ $DRY_RUN = 1 ]; then
    plan "create secrets/ placeholder, render meshcentral/data/config.json for $SERVER_IP, create /var/log/sysnet-portal"
else
    bash scripts/prepare_remote_access.sh "$SERVER_IP" | sed 's/^ *- /  ✓ /'
fi

# =============================================================================
step "Build images and start the stack"
# =============================================================================
if [ $DRY_RUN = 1 ] && ! command -v docker >/dev/null; then
    plan "build and start all services (after Docker is installed in step 1)"
elif [ $DRY_RUN = 1 ]; then
    if [ -f .env ]; then
        $COMPOSE config --quiet && ok "docker-compose.yml is valid with this .env" || warn "docker compose config reports errors (above)"
    fi
    plan "docker compose build && docker compose up -d ($($COMPOSE config --services 2>/dev/null | wc -l) services)"
    running=$(docker ps --format '{{.Names}}' | grep -cxE 'zabbix-server|glpi|grafana|customer-portal-api|victoriametrics' || true)
    [ "$running" -gt 0 ] && echo "  (stack already running here: $running core containers up -- re-run only applies changes)"
else
    # --profile tools: also rebuild zabbix-automation, which 'up' never starts
    # but step 11 runs -- otherwise a stale image keeps running old scripts.
    $COMPOSE --profile tools build
    # zabbix-snmptraps used to be started by hand (docker run); it is a compose
    # service now, and a same-named container outside compose blocks 'up'.
    # Its trap volume is kept.
    if docker ps -a --format '{{.Names}}' | grep -qx zabbix-snmptraps && \
       [ -z "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' zabbix-snmptraps)" ]; then
        docker rm -f zabbix-snmptraps >/dev/null && ok "replaced hand-started zabbix-snmptraps container with the compose service"
    fi
    $COMPOSE up -d
    ok "containers started"
fi

if [ $DRY_RUN = 0 ]; then
    echo "  waiting for services to become healthy (first start can take 5-10 min)..."
    for svc in zabbix-postgres:180 glpi-mariadb:180 zabbix-web:300 victoriametrics:120 grafana:300 glpi:600 nginx-proxy:120; do
        wait_healthy "${svc%%:*}" "${svc##*:}"
    done
fi

# =============================================================================
step "Databases: RAG (pgvector) + TimescaleDB tuning"
# =============================================================================
if [ $DRY_RUN = 1 ]; then
    plan "create Postgres role rag_user + database rag + extension vector + RAG tables (if missing)"
    plan "run scripts/timescaledb_setup.sh once Zabbix has created its schema"
else
    pg() { docker exec -i -e PGOPTIONS='-c client_min_messages=warning' zabbix-postgres psql -U zabbix -d "$1" -v ON_ERROR_STOP=1 -tAc "$2"; }
    if [ "$(pg postgres "SELECT 1 FROM pg_roles WHERE rolname='rag_user'")" = "1" ]; then
        pg postgres "ALTER ROLE rag_user WITH LOGIN PASSWORD '$RAG_DB_PASSWORD'" >/dev/null
    else
        pg postgres "CREATE ROLE rag_user WITH LOGIN PASSWORD '$RAG_DB_PASSWORD'" >/dev/null
    fi
    [ "$(pg postgres "SELECT 1 FROM pg_database WHERE datname='rag'")" = "1" ] || pg postgres "CREATE DATABASE rag OWNER rag_user" >/dev/null
    pg rag "CREATE EXTENSION IF NOT EXISTS vector" >/dev/null
    # Tables as rag_user, so rca-service (which connects as rag_user) owns them
    docker exec -i -e PGPASSWORD="$RAG_DB_PASSWORD" -e PGOPTIONS='-c client_min_messages=warning' zabbix-postgres psql -h 127.0.0.1 -U rag_user -d rag \
        -v ON_ERROR_STOP=1 -q < scripts/rag_schema.sql >/dev/null
    # pgvector's default ef_search (40) gave recall@10 ~0.7 on ~10k docs; 1000 is near-exact at ~200 ms
    pg rag "ALTER DATABASE rag SET hnsw.ef_search = 1000" >/dev/null
    ok "RAG database ready (rag / rag_user / pgvector / rag_documents)"

    for _ in $(seq 1 60); do
        [ "$(pg zabbix "SELECT count(*) FROM information_schema.tables WHERE table_name='history'")" = "1" ] && break
        sleep 10
    done
    if bash ./scripts/timescaledb_setup.sh >/tmp/zabbix-stack-timescale.log 2>&1; then ok "TimescaleDB hypertables/compression configured"
    else warn "TimescaleDB setup failed -- see /tmp/zabbix-stack-timescale.log, retry: ./scripts/timescaledb_setup.sh"; fi
fi

# =============================================================================
step "Zabbix: Admin password + frontend URL"
# =============================================================================
if [ $DRY_RUN = 1 ]; then
    plan "log in as ${ZABBIX_USER:-Admin}; change the factory password 'zabbix' to ZABBIX_PASSWORD if still default"
    plan "set Zabbix frontend URL to https://$SERVER_IP/zabbix/"
    plan "create a Zabbix API token (ZABBIX_API_TOKEN in .env) unless the current one works"
else
    python3 bootstrap/zabbix_bootstrap.py || die "Zabbix bootstrap failed (above)"
    load_env  # picks up ZABBIX_API_TOKEN
fi

# =============================================================================
step "GLPI: install check, API tokens, URLs, default accounts, ticket SLAs"
# =============================================================================
if [ $DRY_RUN = 1 ]; then
    plan "wait for GLPI's auto-install (glpi-mariadb) to finish"
    plan "create GLPI API client + user token (./setup_glpi_api.sh) unless the tokens in .env already work"
    plan "set GLPI url_base to https://$SERVER_IP/glpi"
    plan "set the 'glpi' user's password to GLPI_PASSWORD; disable tech / normal / post-only if still on default passwords"
    plan "create ticket SLAs (setup_glpi_sla.py: Sev 1/2/3 response + resolution)"
else
    echo "  waiting for GLPI auto-install..."
    for _ in $(seq 1 90); do
        [ "$(glpi_sql "SELECT COUNT(*) FROM glpi_users WHERE name='glpi'" || true)" = "1" ] && break
        sleep 10
    done
    [ "$(glpi_sql "SELECT COUNT(*) FROM glpi_users WHERE name='glpi'" || true)" = "1" ] || die "GLPI did not finish installing -- check: docker logs glpi"
    ok "GLPI installed"

    if glpi_api_ok; then ok "GLPI API tokens in .env already work (kept)"
    else
        bash ./setup_glpi_api.sh >/tmp/zabbix-stack-glpi-api.log 2>&1 || die "setup_glpi_api.sh failed -- see /tmp/zabbix-stack-glpi-api.log"
        load_env
        glpi_api_ok && ok "GLPI API client + user token created, saved to .env" || die "GLPI API still rejects the new tokens"
    fi

    glpi_sql "UPDATE glpi_configs SET value='https://$SERVER_IP/glpi' WHERE context='core' AND name='url_base';
              UPDATE glpi_configs SET value='https://$SERVER_IP/glpi/apirest.php' WHERE context='core' AND name='url_base_api';"
    ok "GLPI URLs -> https://$SERVER_IP/glpi"

    # Passwords are bcrypt'd with GLPI's own PHP; the plain value never hits the DB.
    hash_pw() { docker exec glpi php -r 'echo password_hash($argv[1], PASSWORD_DEFAULT);' "$1"; }
    is_default() {
        local h; h=$(glpi_sql "SELECT password FROM glpi_users WHERE name='$1' AND is_active=1")
        [ -n "$h" ] && [ "$(docker exec glpi php -r 'echo password_verify($argv[1], $argv[2]) ? 1 : 0;' "$1" "$h")" = "1" ]
    }
    cur=$(glpi_sql "SELECT password FROM glpi_users WHERE name='glpi'")
    if [ "$(docker exec glpi php -r 'echo password_verify($argv[1], $argv[2]) ? 1 : 0;' "$GLPI_PASSWORD" "$cur")" = "1" ]; then
        ok "'glpi' user already uses GLPI_PASSWORD"
    else
        glpi_sql "UPDATE glpi_users SET password='$(hash_pw "$GLPI_PASSWORD")', password_last_update=NOW() WHERE name='glpi'"
        ok "'glpi' user password set to GLPI_PASSWORD"
    fi
    for u in tech normal post-only; do
        if is_default "$u"; then glpi_sql "UPDATE glpi_users SET is_active=0 WHERE name='$u'"; ok "disabled default account '$u' (was on its factory password)"; fi
    done
fi

# =============================================================================
step "Apply tokens/passwords to the services that use them"
# =============================================================================
if [ $DRY_RUN = 1 ]; then
    plan "docker compose up -d (recreates glpi-webhook, portal, exporters, grafana with the new .env values)"
else
    $COMPOSE up -d >/dev/null
    for svc in glpi-webhook:120 customer-portal-api:180 customer-portal-ui:60 grafana:180 rca-service:120; do
        wait_healthy "${svc%%:*}" "${svc##*:}"
    done
    if docker exec glpi-webhook python /app/setup_glpi_sla.py >/tmp/zabbix-stack-glpi-sla.log 2>&1; then
        ok "GLPI ticket SLAs configured (Sev 1/2/3)"
    else warn "GLPI SLA setup failed -- see /tmp/zabbix-stack-glpi-sla.log, retry: docker exec glpi-webhook python /app/setup_glpi_sla.py"; fi
fi

# =============================================================================
step "Wazuh SIEM (manager, indexer, dashboard)"
# =============================================================================
if [ $NO_WAZUH = 1 ]; then echo "  skipped (--no-wazuh)"
elif [ $DRY_RUN = 1 ]; then plan "install/update Wazuh $( [ -d /opt/wazuh-poc/wazuh-docker/single-node ] && echo '(already present: re-apply overlay)' || echo '4.14.11 in /opt/wazuh-poc/wazuh-docker') + portal wiring + cron/wazuh.cron"
else
    bash scripts/install_wazuh.sh "$SERVER_IP" | sed 's/^ *- /  ✓ /' || warn "Wazuh install failed -- re-run: bash scripts/install_wazuh.sh $SERVER_IP"
fi

# =============================================================================
step "Remote access bootstrap (Sysnet Central, Patch & Scripts, Wazuh rules)"
# =============================================================================
if [ $DRY_RUN = 1 ]; then
    plan "create Sysnet Central admin, portal-automation + token, install Wazuh rules"
else
    bash scripts/bootstrap_remote_access.sh | sed 's/^ *- /  ✓ /' || warn "remote access bootstrap failed -- re-run: bash scripts/bootstrap_remote_access.sh"
fi

# =============================================================================
step "AI models (Ollama)"
# =============================================================================
LLM_MODEL_NAME="${LLM_MODEL:-$(env_get LLM_MODEL)}"; LLM_MODEL_NAME="${LLM_MODEL_NAME:-qwen2.5:3b-instruct-q4_K_M}"
EMBED_MODEL_NAME="${RAG_EMBED_MODEL:-$(env_get RAG_EMBED_MODEL)}"; EMBED_MODEL_NAME="${EMBED_MODEL_NAME:-embeddinggemma}"
if [ $SKIP_LLM = 1 ]; then warn "skipped model pull (--skip-llm): AI assistant / RAG stay off until: docker exec ollama ollama pull $LLM_MODEL_NAME && docker exec ollama ollama pull $EMBED_MODEL_NAME"
elif [ $DRY_RUN = 1 ]; then plan "pull $LLM_MODEL_NAME and $EMBED_MODEL_NAME into the ollama volume (~2.2 GB, once)"
else
    ASSIST_MODEL_NAME="$(env_get ASSISTANT_LLM_MODEL)"; ASSIST_MODEL_NAME="${ASSIST_MODEL_NAME:-qwen2.5:1.5b-instruct-q4_K_M}"
    for m in "$LLM_MODEL_NAME" "$ASSIST_MODEL_NAME" "$EMBED_MODEL_NAME"; do
        docker exec ollama ollama pull "$m" >/dev/null 2>&1 && ok "model $m ready" || warn "pull of $m failed -- retry: docker exec ollama ollama pull $m"
    done
fi

# =============================================================================
step "Host VM agent"
# =============================================================================
if [ $NO_HOST_AGENT = 1 ]; then echo "  skipped (--no-host-agent)"
elif systemctl is-active --quiet zabbix-agent2 2>/dev/null; then ok "zabbix-agent2 already running on this host"
elif [ $DRY_RUN = 1 ]; then plan "install zabbix-agent2 on this VM (host-agent/install_host_agent.sh)"
else
    if bash host-agent/install_host_agent.sh >/tmp/zabbix-stack-host-agent.log 2>&1; then ok "zabbix-agent2 installed on this host"
    else warn "host agent install failed -- see /tmp/zabbix-stack-host-agent.log (the stack works without it)"; NO_HOST_AGENT=1; fi
fi

# =============================================================================
step "Zabbix automation (retention, tags, thresholds, alerting, GLPI + RCA webhooks)"
# =============================================================================
# Run one by one instead of the image's '&&' chain, so one site-specific
# script failing (e.g. a device that doesn't exist here) doesn't stop the
# GLPI / RCA webhook setup that runs last.
AUTOMATION="retention_setup zabbix_tagger event_correlation setup_trigger_dependencies setup_topology_dependencies
setup_sustained_conditions setup_thresholds setup_alerting setup_mail_policy setup_queue_monitoring setup_sophos_firewall
setup_isp_monitoring setup_nvr_isapi setup_glpi_webhook setup_rca_webhook"
[ $NO_HOST_AGENT = 0 ] && AUTOMATION="$AUTOMATION register_host_vm"
if [ $DRY_RUN = 1 ]; then plan "run: $(echo $AUTOMATION | wc -w) scripts in zabbix-automation ($(echo $AUTOMATION | tr '\n' ' '))"
else
    AUTOMATION=$(echo $AUTOMATION | tr '\n' ' ')
    out=$($COMPOSE --profile tools run --rm -T zabbix-automation sh -c \
        "for s in $AUTOMATION; do python \$s.py >/tmp/\$s.log 2>&1 && echo OK \$s || { echo FAIL \$s; tail -3 /tmp/\$s.log | sed 's/^/      /'; }; done" 2>&1 || true)
    echo "$out" | grep -E '^(OK|FAIL) ' | sed -e "s/^OK /  ${G}✓${N} /" -e "s/^FAIL /  ${R}✗${N} /"
    echo "$out" | grep -E '^      ' || true
    failed=$(echo "$out" | grep -c '^FAIL ' || true)
    [ "$failed" = 0 ] || warn "$failed automation script(s) failed -- retry: docker compose --profile tools run --rm zabbix-automation"
fi

# =============================================================================
step "Scheduled jobs (cron)"
# =============================================================================
if [ $NO_CRON = 1 ]; then echo "  skipped (--no-cron)"
elif crontab -l 2>/dev/null | grep -qE 'send_team_report|zabbix_rca_correlate|inventory_sync'; then
    warn "root's crontab already has these jobs -- /etc/cron.d/zabbix-stack NOT installed to avoid running them twice"
    missing=$(for job in reconcile_tickets.py stack_data_sanity.py stack_security_watch.py; do
                  crontab -l 2>/dev/null | grep -q "$job" || echo -n "$job "; done)
    [ -n "$missing" ] && warn "root's crontab lacks: ${missing}-- copy those lines from cron/zabbix-stack.cron into 'crontab -e'"
elif [ $DRY_RUN = 1 ]; then plan "install /etc/cron.d/zabbix-stack ($(grep -cE '^[0-9*]' cron/zabbix-stack.cron) jobs from cron/zabbix-stack.cron)"
else
    sed "s|@STACK_DIR@|$STACK_DIR|g" cron/zabbix-stack.cron > /etc/cron.d/zabbix-stack
    chmod 644 /etc/cron.d/zabbix-stack
    mkdir -p "$STACK_DIR/.state"
    ok "/etc/cron.d/zabbix-stack installed ($(grep -cE '^[0-9*]' cron/zabbix-stack.cron) jobs)"
fi
# Daily security scans shown on the portal Dashboard: DAST (OWASP ZAP, 02:30) and Trivy (03:00)
if [ $NO_CRON = 1 ]; then :
elif [ $DRY_RUN = 1 ]; then plan "install /etc/cron.d/sysnet-dast (ZAP 02:30) and /etc/cron.d/sysnet-trivy (Trivy 03:00)"
else
    for c in sysnet-dast sysnet-trivy; do
        sed "s|@STACK_DIR@|$STACK_DIR|g" cron/$c.cron > /etc/cron.d/$c && chmod 644 /etc/cron.d/$c
    done
    chmod 750 scripts/dast_scan.sh scripts/trivy_scan.sh
    ok "/etc/cron.d/sysnet-dast + sysnet-trivy installed (first results appear after the next night run, or run scripts/dast_scan.sh now)"
fi

# =============================================================================
step "End-to-end connectivity check"
# =============================================================================
if [ $DRY_RUN = 1 ]; then
    plan "check nginx, Zabbix API, Grafana + VictoriaMetrics datasource, GLPI API + SLAs, glpi-webhook, portal login and portal -> Zabbix / GLPI"
else
    sleep 30  # give vmagent one scrape round
    python3 bootstrap/verify.py && VERIFY=ok || VERIFY=fail
    # Factory passwords, global scripts, miner-like processes (same checks
    # the */5 cron job alerts on).
    if sec=$(python3 host-scripts/stack_security_watch.py --no-teams 2>&1); then ok "security checks passed"
    else echo "$sec" | grep '^  - ' ; warn "security checks found problems (above)"; VERIFY=fail; fi
fi

# =============================================================================
echo
echo "${B}============================================================${N}"
if [ $DRY_RUN = 1 ]; then
    echo "${B}  DRY RUN DONE -- nothing was changed. Run without --dry-run to deploy.${N}"
    echo "  Target: https://$SERVER_IP/  (zabbix · grafana · glpi · portal · vm)"
else
    cat > credentials.txt <<EOF
Zabbix stack on $SERVER_IP -- generated $(date). Keep private (also in .env).

Zabbix           https://$SERVER_IP/zabbix/      ${ZABBIX_USER:-Admin} / $ZABBIX_PASSWORD
Grafana          https://$SERVER_IP/grafana/     $GRAFANA_ADMIN_USER / $GRAFANA_ADMIN_PASSWORD
GLPI             https://$SERVER_IP/glpi/        glpi / $GLPI_PASSWORD
Customer portal  https://$SERVER_IP/portal/      $PORTAL_ADMIN_EMAIL / $PORTAL_ADMIN_PASSWORD
VictoriaMetrics  https://$SERVER_IP/vm/vmui/     ${VM_HTTP_USER:-vmadmin} / $VM_HTTP_PASSWORD
Sysnet Central / Wazuh admins: see /root/sysnet-remote-access-credentials.txt
EOF
    chmod 600 credentials.txt
    if [ "$VERIFY" = ok ]; then echo "${G}${B}  DEPLOY COMPLETE -- all connectivity checks passed${N}"
    else echo "${Y}${B}  DEPLOY FINISHED WITH FAILED CHECKS (above) -- fix and re-run ./install.sh${N}"; fi
    echo
    sed -n '3,7p' credentials.txt | sed 's/^/  /'
    echo
    echo "  Logins are saved in $STACK_DIR/credentials.txt (root only)."
    echo "  The certificate is self-signed: the browser will warn once."
fi
if [ ${#WARNINGS[@]} -gt 0 ]; then
    echo; echo "  ${Y}Warnings:${N}"; printf '   - %s\n' "${WARNINGS[@]}"
fi
echo "${B}============================================================${N}"
