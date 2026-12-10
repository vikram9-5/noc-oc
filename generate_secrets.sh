#!/bin/bash
# ============================================
# Generates strong random values for every secret in .env that is
# currently BLANK or still a known default/placeholder (zabbix_password,
# glpi_password, glpi_root_password, admin). Leaves anything you've
# already customized untouched.
#
# Run this ONCE, before the first `docker compose up` / `./deploy.sh`
# (Postgres/MariaDB only apply *_PASSWORD env vars the very first time
# they initialize their data volume -- changing them after that requires
# an in-database password change too, not just editing .env).
#
# Usage: ./generate_secrets.sh
# ============================================
set -e

cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

ENV_FILE=".env"
if [ ! -f "$ENV_FILE" ]; then
    echo "ERROR: $ENV_FILE not found."
    exit 1
fi

gen() { openssl rand -base64 32 | tr -d '=+/' | cut -c1-32; }

# set_if_default KEY current_known_defaults...
set_if_default() {
    local key="$1"; shift
    local defaults=("$@")
    local current
    current=$(grep -E "^${key}=" "$ENV_FILE" | tail -1 | cut -d= -f2-)

    local is_default=0
    # Blank, or still the .env.example placeholder (change_me_...)
    if [ -z "$current" ] || [[ "$current" == change_me* ]] || [[ "$current" == change-me* ]]; then
        is_default=1
    else
        for d in "${defaults[@]}"; do
            [ "$current" = "$d" ] && is_default=1
        done
    fi

    if [ "$is_default" = "1" ]; then
        local newval
        newval=$(gen)
        if grep -qE "^${key}=" "$ENV_FILE"; then
            sed -i "0,/^${key}=.*/s//${key}=${newval}/" "$ENV_FILE"
        else
            echo "${key}=${newval}" >> "$ENV_FILE"
        fi
        echo "  - ${key}: generated new value"
    else
        echo "  - ${key}: already customized, left as-is"
    fi
}

echo "============================================"
echo "  GENERATING PRODUCTION SECRETS -> $ENV_FILE"
echo "============================================"
echo ""

set_if_default ZABBIX_DB_PASSWORD zabbix_password
set_if_default GLPI_DB_PASSWORD glpi_password
set_if_default GLPI_DB_ROOT_PASSWORD glpi_root_password
set_if_default GRAFANA_ADMIN_PASSWORD admin
set_if_default VM_DELETE_AUTH_KEY
set_if_default PORTAL_SECRET_KEY "change-me-in-production-32-chars-min" "change_me_portal_secret_32_chars_min"
set_if_default PORTAL_ADMIN_PASSWORD admin
set_if_default RAG_DB_PASSWORD
set_if_default SEARXNG_SECRET
set_if_default VM_HTTP_PASSWORD
# Guacamole (browser RDP) database
set_if_default GUAC_DB_PASSWORD
# Web logins: install.sh applies these inside Zabbix / GLPI on first deploy
# (both start on their factory defaults, which are listed here as "default").
set_if_default ZABBIX_PASSWORD zabbix change_me_zabbix_web
set_if_default GLPI_PASSWORD glpi change_me_glpi_web

echo ""
echo "============================================"
echo "  ./install.sh applies ZABBIX_PASSWORD / GLPI_PASSWORD inside Zabbix and"
echo "  GLPI, creates the GLPI API tokens and the VictoriaMetrics UI login."
echo "  PORTAL_ADMIN_EMAIL / PORTAL_COMPANY_NAME: edit directly in .env."
echo ""
echo "Done. Review $ENV_FILE, then run ./install.sh"
echo "============================================"
