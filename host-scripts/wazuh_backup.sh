#!/bin/bash
# Nightly Wazuh config backup (manager etc incl. client.keys, API config, compose/.env/certs, custom rules). Keeps 14 days.
set -euo pipefail
D=/home/rajeev/zabbix-stack/backups/wazuh; TS=$(date +%F_%H%M); W=$(mktemp -d)
mkdir -p "$D"; chmod 700 "$D"
M=wazuh-wazuh.manager-1
docker exec $M tar czf - -C /var/ossec etc api/configuration > "$W/manager-etc.tgz"
tar czf "$W/host-config.tgz" -C /opt/wazuh-poc wazuh-docker/single-node/.env wazuh-docker/single-node/docker-compose.yml wazuh-docker/single-node/config custom-rules ROLLBACK.txt
tar czf "$D/wazuh-$TS.tgz" -C "$W" . ; chmod 600 "$D/wazuh-$TS.tgz"; rm -rf "$W"
find "$D" -name "wazuh-*.tgz" -mtime +14 -delete
echo "$(date -Is) OK $D/wazuh-$TS.tgz $(du -h $D/wazuh-$TS.tgz | cut -f1)"
