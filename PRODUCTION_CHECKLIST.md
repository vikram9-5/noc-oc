# PRODUCTION CHECKLIST — audit pass (2026-08-23)

This documents what was found wrong in the uploaded stack and what was
fixed, plus the steps to take before your first deploy. Read this before
running `./deploy.sh`.

## What was wrong (found during audit)

| # | Issue | Risk | Fix |
|---|-------|------|-----|
| 1 | `.env` had every DB/admin password on its factory default (`zabbix_password`, `glpi_password`, `admin`) | Anyone who knows this is a Zabbix stack can guess these instantly | `generate_secrets.sh` (new) fills strong random values; compose now **refuses to start** (`:?required`) if any is still blank |
| 2 | `PORTAL_SECRET_KEY` / `PORTAL_ADMIN_PASSWORD` referenced in `docker-compose.yml`/`config.py` but **absent from `.env`** | Portal ran with a well-known default JWT secret (forgeable logins) and `admin`/`admin` on a public URL | Added to `.env`, made required, wired into `generate_secrets.sh` |
| 3 | `customer-portal-api` CORS: `allow_origins=["*"]` + `allow_credentials=True` | Any website could make authenticated requests to the portal API on behalf of a logged-in user | Restricted to the actual `SERVER_IP` origin |
| 4 | `/vm/` (VictoriaMetrics) proxied by nginx with **no auth** | Anyone on the internet could read *and delete* all monitoring metrics | Added `auth_basic` + `nginx/generate_vm_htpasswd.sh` (new) + `-deleteAuthKey` flag |
| 5 | `backup.sh`/`restore.sh` used **inconsistent Docker volume names** (some project-prefixed, some bare) | `docker run -v <wrong-name>` silently creates an empty volume instead of failing — backups/restores of Grafana/GLPI/VictoriaMetrics/Portal data could silently be empty, with no error | Both scripts now resolve the real compose-project-prefixed name consistently |
| 6 | `portal_data` volume (customer accounts/tenants) wasn't backed up or restored at all | Full data loss of the portal on any disaster-recovery restore | Added to both `backup.sh` and `restore.sh` |
| 7 | No memory/CPU limits on any of the 17 containers | One runaway container (e.g. a bad query) could starve the whole host | Added `mem_limit`/`cpus` to every service |
| 8 | `scripts/zabbix_tagger.py` (the better, newer tagging script — adds customer/env/os/service_type tags) existed but was **never called**; the old, simpler `auto_tag.py` ran instead | Feature silently unused | Removed `auto_tag.py`, wired `zabbix_tagger.py` into `scripts/Dockerfile`'s pipeline |
| 9 | Orphaned duplicate file `zabbix-glpi-webhook/glpi_webhook_server.py` (unreferenced anywhere) | Dead code risk — someone could edit the wrong file and wonder why nothing changes | Removed |
| 10 | No backup rotation | Backups accumulate forever, eventually fills disk | `backup.sh` now deletes backups older than `BACKUP_RETENTION_DAYS` (default 14) |
| 11 | Public Swagger docs (`/api/docs`, `/api/redoc`) always on | Discloses every portal API endpoint/schema to anyone | Off by default; `ENABLE_API_DOCS=true` in `.env` to re-enable for staging |
| 12 | `deploy.sh` had no pre-flight secret check | A blank/placeholder secret would only surface as a confusing mid-build docker error | Added a pre-flight block that checks everything up front with a clear message |

## Critical performance items added (2026-08-24 pass)

| # | Gap (flagged, previously missing) | Fix |
|---|-------|------|
| 13 | `timescale/timescaledb` image was running as plain Postgres — no hypertables, no compression | `scripts/timescaledb_setup.sql` + `.sh` — converts history/trends to compressed hypertables with chunk-level retention; wired into `deploy.sh` |
| 14 | Zabbix pollers/preprocessors/DB syncers left at factory defaults (sized for a handful of hosts) | Scaled via `ZBX_START*` env vars on `zabbix-server` in `docker-compose.yml`, overridable in `.env` |
| 15 | No visibility into whether Zabbix's processing queue is backing up | `scripts/setup_queue_monitoring.py` — adds a `zabbix[queue]` item + trigger, wired into the `zabbix-automation` pipeline |

## Important reliability items added (2026-08-26 pass)

| # | Gap (flagged, previously missing) | Fix |
|---|-------|------|
| 16 | Tags existed (`zabbix_tagger.py`) but were never wired to actual notifications — problems only showed up if someone looked at the UI | `scripts/setup_alerting.py` — SMTP/Telegram media types + a tag/severity-routed Action (opt-in via `.env`, gracefully no-ops if unconfigured) |
| 17 | No trigger dependencies — one unreachable host could fire a wall of derivative alerts alongside the one real "host down" problem | `scripts/setup_trigger_dependencies.py` — same-host-only dependencies (never cross-host, so it can't hide a different host's real problem) |
| 18 | **The `zabbix-agent` container only monitors itself — the actual VM this stack runs on was not monitored at all** (no `/proc`/`/sys` access, no real disk/CPU visibility) | `host-agent/install_host_agent.sh` (installs zabbix-agent2 natively on the VM, outside Docker) + `scripts/register_host_vm.py` (registers it in Zabbix). See README "Monitoring the VM Itself". **This is a manual step you must run — it's not automatic**, since it touches the host OS outside docker-compose's reach. |

## Deploy-blocking bugs found on first real deploy (2026-08-27)

| # | Bug | Fix |
|---|-----|-----|
| 19 | **`docker compose up` failed outright**: `glpi/glpi-project:10.0.16` doesn't exist on Docker Hub at all (`pull access denied`) — this killed the whole `up` and every other image showed "Interrupted" as collateral damage, not because *they* were broken | Corrected to the real official image `glpi/glpi:10.0.26`, fixed the volume path (`/var/glpi`, not `/var/www/html/glpi` — that was for a different, older image), and added the 5 `GLPI_DB_*` env vars required for auto-install (were completely missing, so GLPI would never have auto-configured even once the image pulled) |
| 20 | `timescale/timescaledb:2.16.1-pg15` — TimescaleDB actively prunes old release tags (unlike Grafana/VictoriaMetrics/mariadb), so this pin was a latent risk even though it wasn't the one that failed this time | Switched to `2.28.3-pg15`, a tag directly confirmed present on Docker Hub at the time of this fix |
| 21 | `.env` had two unquoted multi-word values (`PORTAL_COMPANY_NAME=Monitoring Portal`, `HOST_VM_NAME=Docker Host VM`) — `deploy.sh`'s `source .env` interpreted the space as a command separator and tried to run `Portal`/`Host` as commands | Quoted both in `.env` and `.env.example`; verified with an actual `bash -c "source .env"` round-trip, not just eyeballing it |
| 22 | User's Docker install only has `docker-compose` (v1, hyphenated) — `docker compose` (v2 plugin) isn't installed, and it's not available via plain `apt install docker-compose-plugin` without Docker's official apt repo added first | Not a bug in this repo — `deploy.sh` already auto-detects and falls back to `docker-compose` v1 correctly. If you want v2 instead, add Docker's official repo (`https://docs.docker.com/engine/install/ubuntu/`) — optional, v1 works fine here. |

## More deploy-blocking bugs found (2026-08-28)

| # | Bug | Fix |
|---|-----|-----|
| 23 | **`vmagent` crash-looped forever** (`fatal ... cannot expand environment variables: missing "ENV_VAR" env var`). Root cause: `vmagent/scrape.yml` had a documentation comment that literally wrote out the syntax example `%{ENV_VAR}` — vmagent's env-var substitution scans the RAW config file text (including inside YAML comments!) before parsing, so it tried to expand that example text as a real variable named `ENV_VAR` and failed, every single restart | Rewrote the comment in prose, with no literal `%{...}` pattern anywhere except the two real substitutions (`%{GRAFANA_ADMIN_USER}`, `%{GRAFANA_ADMIN_PASSWORD}`). **Lesson embedded in the file itself**: never write that bracket syntax in a comment in `scrape.yml`, even as an example. |
| 24 | A brand-new VM has no Docker installed at all (`docker: command not found`, `docker-compose: command not found`) | Added `install_docker.sh` — installs Docker Engine + the Compose **v2** plugin from Docker's official apt repo (Ubuntu/Debian), so new VMs get `docker compose` (space) from the start instead of hitting the v1-only situation from bug #22 above |
| 25 | **`customer-portal-api` crash-looped on startup**: `AttributeError: module 'bcrypt' has no attribute '__about__'`, cascading into a misleading `ValueError: password cannot be longer than 72 bytes` (that message is a red herring, not an actual password-length problem). Root cause: `passlib==1.7.4` (last released 2020) probes bcrypt via an attribute that bcrypt 4.1+ removed; `requirements.txt` didn't pin bcrypt's own version, so pip resolved the latest (5.0.0), which is incompatible. This is a well-known, still-unfixed passlib/bcrypt issue, not specific to this stack. | Pinned `bcrypt==4.0.1` explicitly in `customer-portal/api/requirements.txt`. **Verified, not just theorized**: reproduced the exact same crash with an unpinned install in an isolated venv, then confirmed hashing/verifying a password works cleanly with the pin. |

## Reporting Portal dashboard rebuild (2026-08-28)

The Customer Reporting Portal's Dashboard was redesigned to match a reference layout the user provided (screenshot used as a **UI/layout reference only** -- all numbers come from the real Zabbix/GLPI/VictoriaMetrics integrations, nothing hardcoded). Along the way, several real backend bugs were found and fixed -- not just cosmetic:

| # | Bug | Fix |
|---|-----|-----|
| 26 | `services/vm.py`'s CPU/Memory/Disk/Network queries used **node_exporter metric names** (`node_cpu_seconds_total`, etc.) which never existed in this stack's data at all -- Zabbix data reaches VictoriaMetrics via `zabbix-exporter/exporter.py`, which publishes metrics as `zabbix_<sanitized item key>{host="..."}`. The Metrics page and any resource gauge were silently always empty. | Rewrote all four queries to match the real naming, using Zabbix's official "Linux by Zabbix agent" template's item keys as defaults -- and made every query overridable via `VM_QUERY_CPU`/`_MEMORY`/`_DISK`/`_NETWORK` in `.env`, since exact item keys vary by template. Queries return `None` (shown as an honest "No data" state), never a fake 0, when nothing matches. |
| 27 | `services/zabbix.py`'s `get_active_problems()` never requested `selectHosts`, so every problem/incident's host was always blank/"Unknown" downstream (Incidents page, Dashboard's top-down-hosts, active alerts list). | Added `selectHosts: ["host", "name"]` (and `selectTags`, useful for future tag-based filtering). |
| 28 | Host up/down status only checked the classic Zabbix-agent `available` field, which stays "unknown" forever for anything monitored via SNMP -- i.e. most switches/firewalls in a typical NOC inventory would never show as correctly up/down. | Added `snmp_available`/`ipmi_available`/`jmx_available` to the host query and a `host_status()` helper that checks all four interface types. |
| 29 | GLPI ticket counts only had "open vs closed", no breakdown matching the reference dashboard's Open/Pending/Resolved/Overdue cards. | Added `get_ticket_breakdown()`, mapping GLPI's real status codes and computing "overdue" from each ticket's own `time_to_resolve` SLA deadline. |
| 30 | No way to show "Application Overview" (is Zabbix/GLPI/Grafana/VictoriaMetrics/the portal itself actually up) without guessing. | Added `services/health.py`, which probes each service's own official health endpoint (Zabbix `/ping`, Grafana `/api/health`, VictoriaMetrics `/health`, GLPI's `apirest.php` -- with a fix so GLPI's expected 400/401-when-unauthenticated response correctly counts as "up", not "down"). |

**Verified, not just theorized**: ran an actual `npm install && npm run build` (Vite) in a sandbox and confirmed it builds clean with zero errors; explicitly checked every new lucide-react icon name against the installed package instead of assuming; constructed a full instance of the new `DashboardStats` Pydantic schema and confirmed it serializes correctly, catching shape mismatches before deploy.

The rest of the app (Login, Incidents, Tickets, Metrics, SLA, Reports, Admin pages) was switched from its original dark theme to match the new light theme via a systematic token remap (`tailwind.config.js` colors + a global `text-slate-100/200/300` → `900/800/700` pass), not a from-scratch redesign of each page -- so they're visually consistent with the new Dashboard but keep their existing layouts/functionality untouched, per the requirement that "current portal functionality/backend integrations stay the same."

**After deploying this**: rebuild the portal images (`docker compose build customer-portal-api customer-portal-ui && docker compose up -d`). If your monitored hosts use different Zabbix templates than "Linux by Zabbix agent", set `VM_QUERY_CPU`/`_MEMORY`/`_DISK`/`_NETWORK` in `.env` to match your actual item keys, or the Resource Utilization gauges will show "No data" (an honest empty state, not an error) rather than made-up numbers.

## Steps before first deploy

0. **Fresh VM only**: if `docker --version` fails, run `sudo ./install_docker.sh` first.
1. `./generate_secrets.sh` — fills every blank/default password in `.env` with a strong random value. Run this **before** the first `docker compose up` (Postgres/MariaDB only apply passwords on first init).
2. `./nginx/generate_vm_htpasswd.sh` — sets the basic-auth login for `/vm/` (VictoriaMetrics UI/API). Without this, `/vm/` rejects everyone (fails closed, not open).
3. Review `.env`:
   - `SERVER_IP` — must be your real server IP/hostname (used for Grafana root URL and portal CORS allow-list).
   - `PORTAL_ADMIN_EMAIL` / `PORTAL_COMPANY_NAME` — cosmetic, edit directly.
4. `./deploy.sh` — brings up the whole stack, waits for health, runs retention/tagging/event-correlation automation, prints access URLs. It will refuse to proceed if step 1/2 weren't done.
5. **After first login to each app**, change these away from their app-level factory defaults and update `.env` to match, then restart the relevant containers:
   - Zabbix `Admin` user → set `ZABBIX_PASSWORD` in `.env`
   - GLPI `glpi` user → set `GLPI_PASSWORD` in `.env`
   - Run `./setup_glpi_api.sh` to generate `GLPI_APP_TOKEN`/`GLPI_USER_TOKEN`
6. Set up a nightly cron for `./backup.sh` (not currently scheduled — run manually, or add via `crontab -e`: `0 2 * * * /path/to/backup.sh >> /var/log/zabbix-backup.log 2>&1`).
7. **Monitor the VM itself, not just the containers**: `sudo ./host-agent/install_host_agent.sh` on the VM, then `docker compose run --rm zabbix-automation python register_host_vm.py`. See README "Monitoring the VM Itself" — without this, the machine's real CPU/disk/RAM is not being watched at all.

## Still worth doing (not done in this pass — flagged, not blocking)

- **GLPI image**: this stack already uses the official `glpi/glpi-project:10.0.16` (good — earlier community `diouxx/glpi` image had a self-updating-on-restart problem; that's already resolved here).
- **Alerting**: no Zabbix email/Telegram media type is configured yet, so problems only show up in the UI/Grafana/GLPI until someone looks. Worth adding a media type + action once you have SMTP or a Telegram bot token (the `.env` fields for both already exist, just unused so far).
- **Stack self-monitoring**: nothing currently alerts you if a *container itself* goes down (as opposed to Zabbix detecting a monitored host going down). Consider a small watchdog cron hitting each service's healthcheck.
- **TLS certificate**: confirm `nginx/ssl/server.crt`/`server.key` is a real certificate (Let's Encrypt or your CA), not a self-signed placeholder, before going live.
- Re-verify image tag pins (`timescale/timescaledb:2.16.1-pg15`, `victoriametrics/victoria-metrics:v1.104.0`, `grafana/grafana:11.3.2`, etc.) against current releases periodically — they were reasonable, deliberately-pinned choices at the time this stack was built, not bare `:latest`, but "current" moves on.
