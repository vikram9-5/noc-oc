#!/bin/bash
# ============================================
# Generates nginx/.htpasswd-vm, which protects the /vm/ (VictoriaMetrics)
# path behind HTTP basic auth. Run this ONCE before first deploy, and
# again any time you want to rotate the password.
#
# Usage:
#   ./nginx/generate_vm_htpasswd.sh [username]
# If no username given, defaults to "vmadmin". You'll be prompted for a
# password (or set VM_HTTP_PASSWORD env var to script it non-interactively).
# ============================================
set -e

cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

USERNAME="${1:-vmadmin}"

if [ -n "$VM_HTTP_PASSWORD" ]; then
    PASSWORD="$VM_HTTP_PASSWORD"
else
    read -s -p "Password for VictoriaMetrics UI user '$USERNAME': " PASSWORD
    echo ""
fi

if [ -z "$PASSWORD" ]; then
    echo "ERROR: empty password, aborting."
    exit 1
fi

docker run --rm httpd:2.4-alpine htpasswd -Bbn "$USERNAME" "$PASSWORD" > .htpasswd-vm

echo "Written: $(pwd)/.htpasswd-vm"
echo "Reload nginx to apply: docker compose restart nginx-proxy"
echo "Access VictoriaMetrics UI at: https://<SERVER_IP>/vm/vmui/ (login with '$USERNAME')"
