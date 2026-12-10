#!/bin/bash
# =============================================================================
# Remote access + Patch & Scripts bootstrap, run AFTER `docker compose up`
# (called by install.sh; idempotent: every part checks first and skips if done)
#   1. Guacamole : create admin "sysnet-admin" (random password), disable the
#                  factory guacadmin/guacadmin account. TOTP is enforced by env.
#   2. MeshCentral (Sysnet Central): site admin "sysnet-admin", device group
#                  "Sysnet Managed", limited service account "portal-automation"
#                  (TOTP enrolled, rights: remote control + agent console +
#                  remote command, no terminal/files/registry) and its login
#                  token -> secrets/mesh-portal-token.json (root only)
#   3. Wazuh     : custom rules (if a Wazuh manager container runs here) and the
#                  host agent's localfile for /var/log/sysnet-portal (if installed)
# New passwords go to /root/sysnet-remote-access-credentials.txt (600), never stdout.
# =============================================================================
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STACK_DIR="$PWD"
CRED=/root/sysnet-remote-access-credentials.txt
umask 077
touch "$CRED"; chmod 600 "$CRED"
genpw() { echo "Sx$(openssl rand -hex 10)9Q"; }   # >=12 chars, upper+lower+digit (MeshCentral policy)
note() { echo "  - $*"; }
env_get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'; }

# ---------------------------------------------------------------- 1. Guacamole
gsql() { docker exec -i guac-db psql -U guacamole_user -d guacamole_db -Atq "$@"; }
if docker ps --format '{{.Names}}' | grep -qx guac-db; then
    for i in $(seq 1 30); do gsql -c 'select 1' >/dev/null 2>&1 && break; sleep 2; done
    if [ "$(gsql -c "select count(*) from guacamole_entity where name='sysnet-admin' and type='USER'")" = "0" ]; then
        PW=$(genpw)
        gsql <<SQL
INSERT INTO guacamole_entity (name, type) VALUES ('sysnet-admin', 'USER');
INSERT INTO guacamole_user (entity_id, password_salt, password_hash, password_date)
  SELECT entity_id, decode(md5(random()::text) || md5(random()::text), 'hex'), sha256(convert_to(md5(random()::text),'UTF8')), now()
  FROM guacamole_entity WHERE name='sysnet-admin' AND type='USER';
SQL
        # set the real password: SHA256(password + HEX(salt)), Guacamole's JDBC format
        gsql -c "UPDATE guacamole_user u SET password_hash = sha256(convert_to('$PW' || upper(encode(u.password_salt,'hex')),'UTF8'))
                 FROM guacamole_entity e WHERE e.entity_id=u.entity_id AND e.name='sysnet-admin';"
        gsql -c "INSERT INTO guacamole_system_permission (entity_id, permission)
                 SELECT entity_id, p::guacamole_system_permission_type FROM guacamole_entity,
                 unnest(ARRAY['CREATE_CONNECTION','CREATE_CONNECTION_GROUP','CREATE_SHARING_PROFILE','CREATE_USER','CREATE_USER_GROUP','ADMINISTER']) p
                 WHERE name='sysnet-admin' AND type='USER';"
        gsql -c "INSERT INTO guacamole_user_permission (entity_id, affected_user_id, permission)
                 SELECT e.entity_id, u.user_id, p::guacamole_object_permission_type FROM guacamole_entity e
                 JOIN guacamole_user u ON u.entity_id=e.entity_id, unnest(ARRAY['READ','UPDATE','ADMINISTER']) p
                 WHERE e.name='sysnet-admin';"
        printf 'Guacamole  https://<server>/guacamole/   sysnet-admin / %s   (TOTP enrolment on first login)\n' "$PW" >> "$CRED"
        note "Guacamole: admin sysnet-admin created (password in $CRED)"
    else
        note "Guacamole: sysnet-admin exists"
    fi
    gsql -c "UPDATE guacamole_user u SET disabled=true, password_hash=sha256(convert_to(md5(random()::text),'UTF8'))
             FROM guacamole_entity e WHERE e.entity_id=u.entity_id AND e.name='guacadmin' AND u.disabled=false;" \
        && note "Guacamole: factory guacadmin disabled"
else
    note "Guacamole: guac-db not running, skipped"
fi

# ---------------------------------------------------------------- 2. MeshCentral
MC="node /opt/meshcentral/meshcentral/meshcentral.js --datapath /opt/meshcentral/meshcentral-data"
TOKFILE=secrets/mesh-portal-token.json
if docker ps --format '{{.Names}}' | grep -qx meshcentral; then
    if ! grep -q '"user/mesh/sysnet-admin"' meshcentral/data/meshcentral.db 2>/dev/null; then
        PW=$(genpw)
        docker compose stop meshcentral >/dev/null
        docker compose run --rm --no-deps -T --entrypoint sh meshcentral -c \
            "$MC --createaccount sysnet-admin --pass '$PW' --domain mesh --name 'Sysnet IT Admin' >/dev/null && $MC --adminaccount sysnet-admin --domain mesh >/dev/null"
        docker compose start meshcentral >/dev/null
        printf 'Sysnet Central https://<server>/mesh/   sysnet-admin / %s   (MFA enrolment forced on first login)\n' "$PW" >> "$CRED"
        note "Sysnet Central: site admin sysnet-admin created (password in $CRED)"
        sleep 20
    else
        note "Sysnet Central: sysnet-admin exists"
    fi

    if ! grep -q '"tokenUser"' "$TOKFILE" 2>/dev/null; then
        for i in $(seq 1 30); do docker exec meshcentral sh -c 'wget -q -O /dev/null http://127.0.0.1:4430/mesh/ 2>/dev/null' && break; sleep 3; done
        LTK=$(docker exec meshcentral sh -c "$MC --logintokenkey 2>/dev/null" | grep -E '^[0-9a-f]{40,}$' | tail -1)
        [ -n "$LTK" ] || { echo "  ! could not read the MeshCentral login token key"; exit 1; }
        CTL="cd /opt/meshcentral/meshcentral && node meshctrl.js --url ws://127.0.0.1:4430/mesh/ --logindomain mesh --loginkey \$K --loginuser sysnet-admin"
        SPW=$(genpw)
        docker exec -e K="$LTK" -e PW="$SPW" meshcentral sh -c "
            $CTL RemoveUser --userid user/mesh/portal-automation >/dev/null 2>&1 || true
            $CTL AddUser --user portal-automation --pass \"\$PW\" --realname 'Portal Automation' --rights nonewgroups,nonewdevices >/dev/null
            $CTL ListDeviceGroups --json 2>/dev/null | grep -q '\"name\": \"Sysnet Managed\"' || $CTL AddDeviceGroup --name 'Sysnet Managed' --desc 'Devices managed by Patch & Scripts' >/dev/null"
        # meshctrl has no flag for MESHRIGHT_REMOTECOMMAND (131072): use a temporary patched copy, then delete it
        docker exec -e K="$LTK" meshcentral sh -c "
            cd /opt/meshcentral/meshcentral && L=\$(grep -n 'if (args.remotecontrol) { meshrights |= 8; }' meshctrl.js | head -1 | cut -d: -f1) &&
            sed \"\${L}s/\$/ if (args.remotecommand) { meshrights |= 131072; }/\" meshctrl.js > meshctrl-tmp.js &&
            node meshctrl-tmp.js --url ws://127.0.0.1:4430/mesh/ --logindomain mesh --loginkey \$K --loginuser sysnet-admin \
              AddUserToDeviceGroup --group 'Sysnet Managed' --userid portal-automation --remotecontrol --agentconsole --remotecommand --noterminal --nofiles --noregistry >/dev/null;
            rm -f meshctrl-tmp.js"
        docker cp scripts/mesh_service_account.js meshcentral:/tmp/msa.js
        TMP=$(mktemp)
        docker exec -e MU=portal-automation -e MP="$SPW" -e EXPIRE="${MESH_TOKEN_EXPIRE_MINUTES:-129600}" meshcentral node /tmp/msa.js > "$TMP"
        docker exec meshcentral rm -f /tmp/msa.js
        python3 - "$TMP" "$TOKFILE" <<'PY'
import json, os, sys
d = json.load(open(sys.argv[1]))
fd = os.open(sys.argv[2], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, json.dumps({"tokenUser": d["tokenUser"], "tokenPass": d["tokenPass"]}).encode()); os.close(fd)
PY
        rm -f "$TMP"
        docker exec -e K="$LTK" meshcentral sh -c "$CTL EditUser --userid user/mesh/portal-automation --rights nonewgroups,nonewdevices,locksettings >/dev/null"
        printf 'Sysnet Central service account portal-automation: password %s (TOTP enrolled; the portal uses only the token in %s)\n' "$SPW" "$STACK_DIR/$TOKFILE" >> "$CRED"
        docker compose up -d --no-deps customer-portal-api >/dev/null
        note "Sysnet Central: portal-automation + login token ready (group 'Sysnet Managed'; add other groups the same way)"
    else
        note "Sysnet Central: portal token exists"
    fi
else
    note "Sysnet Central: meshcentral not running, skipped"
fi

# ---------------------------------------------------------------- 3. Wazuh
MGR=$(docker ps --format '{{.Names}}' | grep -E 'wazuh.*manager' | head -1 || true)
if [ -n "$MGR" ]; then
    for f in wazuh/custom-rules/*_rules.xml; do docker cp "$f" "$MGR:/var/ossec/etc/rules/$(basename "$f")"; done
    for f in wazuh/custom-rules/*_decoders.xml; do [ -f "$f" ] && docker cp "$f" "$MGR:/var/ossec/etc/decoders/$(basename "$f")"; done
    docker exec "$MGR" sh -c 'chown wazuh:wazuh /var/ossec/etc/rules/sysnet_*.xml /var/ossec/etc/decoders/sysnet_*.xml 2>/dev/null; /var/ossec/bin/wazuh-control restart >/dev/null'
    note "Wazuh: custom rules/decoders installed in $MGR"
else
    note "Wazuh: no manager container on this host, rules not installed (copy wazuh/custom-rules/ to your manager)"
fi
OSSEC=/var/ossec/etc/ossec.conf
if [ -f "$OSSEC" ] && ! grep -q portal-security.json "$OSSEC"; then
    cp -p "$OSSEC" "$OSSEC.bak-$(date +%F)-portal"
    python3 - "$OSSEC" wazuh/host-agent-localfile.xml <<'PY'
import sys
p, snip = sys.argv[1], open(sys.argv[2]).read()
s = open(p).read(); i = s.rindex("</ossec_config>")
open(p, "w").write(s[:i] + snip + "\n" + s[i:])
PY
    systemctl restart wazuh-agent 2>/dev/null || true
    note "Wazuh agent: now reads /var/log/sysnet-portal/portal-security.json"
fi
