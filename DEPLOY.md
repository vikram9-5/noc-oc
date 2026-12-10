# One-click deploy

Zabbix 7.4 · GLPI 10 · Grafana 11 (VictoriaMetrics datasource) · Customer portal · RCA / AI assistant

## New server

Ubuntu 22.04/24.04, 8 GB RAM minimum (16 GB with the AI assistant), 40 GB free disk,
ports 80, 443 and 10051 free.

```bash
git clone <your-repo-url> zabbix-stack
cd zabbix-stack
sudo ./install.sh --dry-run     # what it will do on this host, changes nothing
sudo ./install.sh               # deploy
```

That's all. `install.sh`:

1. Installs Docker if needed and checks RAM, disk and ports.
2. Creates `.env` with **this host's IP** (`SERVER_IP`, detected, or `--ip 10.x.x.x`) and random passwords.
3. Creates a self-signed HTTPS certificate for that IP and the VictoriaMetrics UI login.
4. Builds and starts all containers.
5. Sets up the RAG database (pgvector) and TimescaleDB.
6. Changes the Zabbix `Admin` password from the factory default and sets the Zabbix URL.
7. Sets up GLPI automatically: waits for its auto-install, creates the API tokens, sets the GLPI URL, changes the `glpi` password, disables the default `tech/normal/post-only` accounts and creates the Sev 1/2/3 ticket SLAs.
8. Restarts the services that use the new tokens.
9. Pulls the AI models.
10. Installs `zabbix-agent2` on the VM.
11. Runs the Zabbix automation: tags, thresholds, alerting, Zabbix → GLPI webhook and RCA.
12. Installs the cron jobs to `/etc/cron.d/zabbix-stack`.
13. Checks end to end through `https://<IP>/`: Zabbix API, Grafana + VictoriaMetrics datasource, GLPI API + SLAs, webhook, portal login and portal → Zabbix/GLPI.

Logins are printed at the end and saved to `credentials.txt` (root-only, not committed).

Re-running `./install.sh` is safe: finished steps are skipped and working passwords/tokens are kept.

Options: `--ip <addr>`, `--dry-run`, `--skip-llm`, `--no-host-agent`, `--no-cron`.

## URLs

| | |
|---|---|
| Zabbix | `https://<IP>/zabbix/` |
| Grafana | `https://<IP>/grafana/` (VictoriaMetrics is the default datasource; Zabbix datasource also provisioned) |
| GLPI | `https://<IP>/glpi/` |
| Customer portal | `https://<IP>/portal/` |
| VictoriaMetrics UI | `https://<IP>/vm/vmui/` |

## What is not in Git

`.env`, `credentials.txt`, `nginx/ssl/`, `nginx/.htpasswd-vm` (all generated per host)
and the data volumes (Zabbix history, GLPI tickets, metrics). Move data between
servers with `backup.sh` / `restore.sh`, not through Git.


## Remote access, Patch & Scripts, MFA (added 2026-12-10)

`./install.sh` now also:

1. **Before start** (`scripts/prepare_remote_access.sh`): renders `meshcentral/data/config.json` from
   `meshcentral/config.json.template` with this server's IP and a fresh random login key, creates the
   `secrets/mesh-portal-token.json` placeholder and `/var/log/sysnet-portal`.
2. **After start** (`scripts/bootstrap_remote_access.sh`, idempotent):
   - Guacamole: creates `sysnet-admin` (random password) and disables the factory `guacadmin`.
     RDP connections are added in the Guacamole UI (they are site-specific).
   - Sysnet Central: creates site admin `sysnet-admin`, device group `Sysnet Managed`, and the limited
     service account `portal-automation` (TOTP enrolled) with a login token valid for
     `MESH_TOKEN_EXPIRE_MINUTES` (default 90 days) written to `secrets/mesh-portal-token.json`.
   - Wazuh: copies `wazuh/custom-rules/*.xml` into a local Wazuh manager container (if any) and adds the
     portal security log to the host Wazuh agent (if installed).
   - New passwords are written only to `/root/sysnet-remote-access-credentials.txt` (root, 600).

After the first deploy:

- Portal admins: **Patch & Scripts → Set up MFA**, then log in again with the code.
- Add at least one **Patch approver** (another admin). High/medium-risk scripts run only after approval.
- Sysnet Central: log in as `sysnet-admin`, enrol MFA, add agents to **Sysnet Managed**.
- Token rotation: delete `secrets/mesh-portal-token.json`, run `bash scripts/bootstrap_remote_access.sh`.

Never commit: `.env`, `secrets/`, `meshcentral/data|files|backups|recordings/`, `nginx/ssl/` (see `.gitignore`).
