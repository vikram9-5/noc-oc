#!/bin/bash
# Off-host copy of the newest nightly Wazuh backup (audit M7, 2026-12-09). Root cron 02:45.
# The backup holds secrets (.env, client.keys, certs), so it is encrypted (AES-256, PBKDF2) before upload.
#   Key:   /root/.wazuh-backup.key  (root-only; ALSO keep a copy offline, e.g. password manager - without it the copy is useless)
#   Target: OCI Object Storage pre-authenticated request (PAR) URL for a bucket, write-only, in /root/.wazuh-offhost-par (root-only)
# Restore: curl -o x.enc "<object url>"; openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass file:KEY -in x.enc -out x.tgz
set -euo pipefail
D=/home/rajeev/zabbix-stack/backups/wazuh
KEY=/root/.wazuh-backup.key
PARF=/root/.wazuh-offhost-par
STATE=/var/lib/wazuh-backup/offhost_last_ok
mkdir -p "$(dirname $STATE)"
[ -s "$KEY" ] || { echo "$(date -Is) ERROR no key $KEY"; exit 1; }
[ -s "$PARF" ] || { echo "$(date -Is) SKIP not configured: put the bucket PAR URL (ending with /o/) in $PARF"; exit 2; }
F=$(ls -t "$D"/wazuh-*.tgz | head -1)
E=$(mktemp --suffix=.enc); trap 'rm -f "$E"' EXIT
openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass file:"$KEY" -in "$F" -out "$E"
N="$(hostname)/$(basename "$F").enc"
CODE=$(curl -sS -o /dev/null -w '%{http_code}' -X PUT --data-binary @"$E" "$(cat "$PARF")$N")
if [ "$CODE" = "200" ]; then date +%s > "$STATE"; echo "$(date -Is) OK uploaded $N ($(du -h "$E" | cut -f1))"; else echo "$(date -Is) ERROR upload HTTP $CODE"; exit 1; fi
