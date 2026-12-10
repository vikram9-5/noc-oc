#!/bin/bash
# ============================================
# Installs Docker Engine + the Docker Compose v2 plugin from Docker's
# OFFICIAL apt repository (not Ubuntu's older docker.io package) on a
# fresh VM, so `docker compose` (with a space) works out of the box --
# unlike an earlier VM in this deployment that only had the old
# standalone `docker-compose` (v1, hyphenated, no longer maintained).
#
# Run this ONCE on a brand-new VM, as root or with sudo, BEFORE
# ./generate_secrets.sh / ./deploy.sh:
#   sudo ./install_docker.sh
# ============================================
set -e

if [ "$EUID" -ne 0 ]; then
    echo "ERROR: run this as root (sudo ./install_docker.sh)"
    exit 1
fi

echo "============================================"
echo "  Installing Docker Engine + Compose v2 plugin"
echo "============================================"

echo "[1/5] Removing any conflicting older packages (safe if none installed)..."
for pkg in docker.io docker-doc docker-compose docker-compose-v2 podman-docker containerd runc; do
    apt-get remove -y "$pkg" 2>/dev/null || true
done

echo "[2/5] Installing prerequisites..."
apt-get update -qq
apt-get install -y ca-certificates curl gnupg

echo "[3/5] Adding Docker's official GPG key + apt repository..."
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc

. /etc/os-release
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list

echo "[4/5] Installing docker-ce, containerd, and the compose/buildx plugins..."
apt-get update -qq
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

echo "[5/5] Enabling Docker and adding $(logname 2>/dev/null || echo "$SUDO_USER") to the docker group..."
systemctl enable docker
systemctl start docker

REAL_USER="${SUDO_USER:-$(logname 2>/dev/null || echo root)}"
if [ "$REAL_USER" != "root" ]; then
    usermod -aG docker "$REAL_USER"
    echo "  - Added '$REAL_USER' to the docker group. Log out and back in (or run"
    echo "    'newgrp docker') for this to take effect without sudo."
fi

echo ""
echo "============================================"
echo "  DONE. Verifying:"
docker --version
docker compose version
echo "============================================"
echo "  Next: cd back into zabbix-stack and run:"
echo "    ./generate_secrets.sh"
echo "    ./nginx/generate_vm_htpasswd.sh"
echo "    ./deploy.sh"
echo "============================================"
