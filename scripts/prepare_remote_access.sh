#!/bin/bash
# =============================================================================
# Remote access + Patch & Scripts: files that must exist BEFORE `docker compose up`
# (called by install.sh; safe to re-run, never overwrites existing state)
#   - secrets/mesh-portal-token.json  (placeholder "{}" until bootstrap fills it;
#     a missing file would make Docker create a DIRECTORY at the mount point)
#   - meshcentral/data/config.json    (rendered from meshcentral/config.json.template)
#   - meshcentral branding images, data/files/backups/recordings dirs
#   - /var/log/sysnet-portal          (portal security events for the host Wazuh agent)
# Usage: scripts/prepare_remote_access.sh <server-ip>
# =============================================================================
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IP="${1:?usage: $0 <server-ip>}"
umask 077

mkdir -p secrets && chmod 700 secrets
if [ ! -s secrets/mesh-portal-token.json ]; then
    echo '{}' > secrets/mesh-portal-token.json
    echo "  - secrets/mesh-portal-token.json: placeholder created (filled by bootstrap_remote_access.sh)"
fi
chmod 600 secrets/mesh-portal-token.json

umask 022
mkdir -p meshcentral/data meshcentral/files meshcentral/backups meshcentral/recordings
chmod 700 meshcentral/recordings
if [ ! -f meshcentral/data/config.json ]; then
    KEY=$(openssl rand -hex 24)
    sed -e "s/__SERVER_IP__/$IP/g" -e "s/__MESH_LOGIN_KEY__/$KEY/g" meshcentral/config.json.template > meshcentral/data/config.json
    chmod 600 meshcentral/data/config.json
    echo "  - meshcentral/data/config.json: rendered for $IP (new random login key)"
else
    echo "  - meshcentral/data/config.json: exists, left as-is"
fi
for f in sysnet-title.png sysnet-login.png; do
    [ -f "meshcentral/data/$f" ] || cp "meshcentral/branding/$f" "meshcentral/data/$f"
done

mkdir -p /var/log/sysnet-portal && chmod 750 /var/log/sysnet-portal
touch /var/log/sysnet-portal/portal-security.json && chmod 640 /var/log/sysnet-portal/portal-security.json
echo "  - /var/log/sysnet-portal ready"
