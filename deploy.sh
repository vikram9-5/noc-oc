#!/bin/bash
# Kept for old habits / docs: the one-click deploy is ./install.sh now
# (detects this host's IP, generates secrets, sets up GLPI + Zabbix and
# verifies connectivity). The previous version is deploy.sh.bak-2026-10-15-oneclick.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install.sh" "$@"
