#!/bin/bash
# Delete Wazuh manager raw alert/archive files older than 30 days (indexer data is handled by ISM policy sysnet-retention-30d).
docker exec wazuh-wazuh.manager-1 sh -c "find /var/ossec/logs/alerts /var/ossec/logs/archives -type f -mtime +30 -print -delete; find /var/ossec/logs/alerts /var/ossec/logs/archives -mindepth 1 -type d -empty -delete" | sed "s/^/$(date -I) deleted /"
