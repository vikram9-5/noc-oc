# 🛰️ NOC-OC: Sysnet Monitoring, ITSM, SIEM & Remote Operations Stack

> **One repo, one command:** infrastructure monitoring (Zabbix), helpdesk (GLPI),
> metrics and dashboards (VictoriaMetrics + Grafana), AI root-cause analysis,
> security monitoring (Wazuh SIEM), remote support (Sysnet Central),
> patching and script push, and a multi-tenant customer portal, all behind one nginx with TLS.

---

## 🚀 One-Click Deploy

On a fresh Ubuntu 22.04/24.04 VM (8 vCPU / 16 GB RAM / 200 GB disk recommended, root access):

```bash
git clone https://github.com/vikram9-5/noc-oc.git /opt/noc-oc
cd /opt/noc-oc
sudo ./install.sh --dry-run      # show the plan, change nothing
sudo ./install.sh                # deploy (server IP is detected)
# sudo ./install.sh --ip 10.1.2.3   # or give the IP users will open
```

`install.sh` is safe to re-run; each step checks what is already done. It does:

| # | Step (as printed by install.sh) | Details |
|---|---|---|
| 1 | Pre-flight checks | Docker, compose, disk, ports. No Docker yet? run `sudo ./install_docker.sh` first |
| 2 | Environment and server IP | `.env` from `.env.example`; `generate_secrets.sh` fills every password/key |
| 3 | TLS + VictoriaMetrics login | self-signed certificate for the server IP, VM UI basic-auth |
| 4 | Remote access prerequisites | Sysnet Central config from `meshcentral/config.json.template` with a fresh login key |
| 5 | Build images and start | `docker compose build && up -d`, waits for health |
| 6 | Databases, Zabbix, GLPI | pgvector/TimescaleDB, Zabbix admin, GLPI API tokens and SLAs, token wiring |
| 7 | Wazuh SIEM | `scripts/install_wazuh.sh` (skip with `--no-wazuh`) |
| 8 | Remote access bootstrap | `scripts/bootstrap_remote_access.sh`: Sysnet Central admin, `portal-automation` account, Wazuh rules |
| 9 | AI models | Ollama models (skip with `--skip-llm`) |
| 10 | Host agent, Zabbix automation, cron, check | agent2 on the VM, retention/tags/alerting, `/etc/cron.d/zabbix-stack` + `/etc/cron.d/sysnet-wazuh`, end-to-end test |

**Where the passwords go (root-only files, never in Git):**

- `credentials.txt`: Zabbix, GLPI, Grafana, portal, VictoriaMetrics
- `/root/sysnet-remote-access-credentials.txt`: Sysnet Central, Wazuh dashboard

### After the first deploy (manual, by design)

1. Log in to every UI and **change the generated admin passwords** if your policy needs it.
2. Portal: **Patch & Scripts → Set up MFA**, then add at least one **patch approver** (a different admin).
3. **Lost or new phone (portal MFA):** Settings → **MFA** → *Reset my MFA* (code from the old phone), or another admin
   signed in with MFA clicks *Reset MFA* for you. If no admin can, run on the server: `sudo scripts/mfa_reset.sh <email>`.
   Every reset is audited and raises a Wazuh alert (rules 100415-100417).
4. Sysnet Central (`/mesh/`): log in as `sysnet-admin`, enrol MFA, install agents into **Sysnet Managed**.
5. Install Zabbix / Wazuh agents on the machines you monitor (enrollment password: `ENROLL_PASSWORD`
   in `/opt/wazuh-poc/wazuh-docker/single-node/.env`).
6. Set `ADMIN_ALLOW_CIDRS` in `.env` to the networks allowed to open admin UIs, then `./nginx/generate_admin_allow.sh`.

### Moving an existing server (data)

Code comes from Git; **data comes from backups**. On the old server run `./backup.sh`, copy the
`/root/zabbix-backup-*` folder, then on the new one run `./install.sh` followed by `./restore.sh <folder>`.
Wazuh is backed up separately by `host-scripts/wazuh_backup.sh`.

---

## 🌐 What You Get (URLs)

| URL (`https://<SERVER_IP>`) | Service |
|---|---|
| `/` | Zabbix |
| `/glpi/` | GLPI helpdesk |
| `/grafana/` | Grafana dashboards |
| `/portal/` | Customer & admin portal (reports, tickets, SIEM, Remote Desktop, Patch & Scripts) |
| `/vm/vmui/` | VictoriaMetrics UI |
| `/wazuh/` | Wazuh SIEM dashboard |
| `/mesh/` | Sysnet Central (remote support with user consent + session recording) |
| `/guacamole/`, `/rdp/*` | old links, redirect to Sysnet Central (Guacamole was removed on 2026-12-11) |

Admin UIs are limited to `ADMIN_ALLOW_CIDRS`.

## 🔐 What Is NOT in This Repo (on purpose)

`.env`, `credentials.txt`, `nginx/ssl/`, `secrets/`, `meshcentral/data|files|backups|recordings/`
(server keys, user DB, recordings with personal data), Wazuh `single-node/.env` and certificates,
backups. They are generated on install or restored from backup; see `.gitignore`.

> ⚠️ Keep this repository **private**. It contains internal network details (example IPs,
> host maps) that should be reviewed for each site.

---

## 📦 What's In This Stack

`docker-compose.yml` defines **19 services** (`zabbix-automation` is a
one-shot job under the `tools` profile, so 18 stay running).

| # | Service (container) | Image | Purpose |
|---|---------|-------|---------|
| 1 | **postgres** (`zabbix-postgres`) | `timescale/timescaledb:2.28.3-pg15` | Zabbix DB (TimescaleDB) + `rag` DB for RCA similarity search |
| 2 | **zabbix-server** | `zabbix/zabbix-server-pgsql:alpine-7.4.6` | Core Zabbix monitoring engine |
| 3 | **zabbix-web** | `zabbix/zabbix-web-nginx-pgsql:alpine-7.4.6` | Zabbix web UI + **JSON-RPC API** (`/api_jsonrpc.php`) |
| 4 | **zabbix-web-service** | `zabbix/zabbix-web-service:alpine-7.4.6` | PDF report rendering for Zabbix |
| 5 | **zabbix-agent** | `zabbix/zabbix-agent2:alpine-7.4.6` | Agent container (monitors only itself, see [Monitoring the VM](#️-monitoring-the-vm-itself-not-just-the-containers)) |
| 6 | **glpi-mariadb** | `mariadb:10.11.9` | GLPI helpdesk database |
| 7 | **glpi** | `glpi/glpi:10.0.26` | IT helpdesk & ticketing (ITSM) + **REST API** (`/apirest.php`) |
| 8 | **glpi-webhook** | *(build: `zabbix-glpi-integration/`)* | Zabbix alerts → GLPI tickets, inventory sync, AI ticket triage |
| 9 | **rca-service** | *(build: `rca-service/`)* | LLM root-cause analysis for Zabbix problems + RAG search |
| 10 | **victoriametrics** | `victoriametrics/victoria-metrics:v1.104.0` | Long-term metrics storage (Prometheus-compatible) |
| 11 | **grafana** | `grafana/grafana:11.3.2` | Dashboards for Zabbix + VictoriaMetrics data |
| 12 | **vmagent** | `victoriametrics/vmagent:v1.104.0` | Scrapes internal service metrics → VictoriaMetrics |
| 13 | **glpi-exporter** | *(build: `glpi-exporter/`)* | GLPI ticket stats → VictoriaMetrics (every 30s) |
| 14 | **zabbix-exporter** | *(build: `zabbix-exporter/`)* | Zabbix item values → VictoriaMetrics (every 60s) |
| 15 | **zabbix-automation** | *(build: `scripts/`)* | One-shot: retention, tagging, alerting, webhooks, thresholds |
| 16 | **ollama** | `ollama/ollama:0.40.3` | Local CPU LLM (`qwen2.5:3b`) + embeddings (`embeddinggemma`) |
| 17 | **customer-portal-api** | *(build: `customer-portal/api/`)* | FastAPI backend for the customer portal |
| 18 | **customer-portal-ui** | *(build: `customer-portal/ui/`)* | React SPA, the customer-facing dashboard |
| 19 | **nginx-proxy** | `nginx:1.27-alpine` | TLS termination + reverse proxy for every web UI/API |

---

## 🗺️ Architecture

```
                         Internet / LAN
                               │
         HTTPS 443 / HTTP 80   │            Zabbix agents / proxies
       (80 → 301 to 443)       │            (active checks, sender)
                               ▼                       │ TCP 10051
┌──────────────────────────── nginx-proxy ─────────────┼─────────────┐
│ /zabbix/  /grafana/  /glpi  /vm/ (basic-auth)  /portal  /api/       │
└───┬──────────┬─────────┬──────────┬───────────┬──────────┬──────────┘
    ▼          ▼         ▼          ▼           ▼          ▼   │
zabbix-web  grafana    glpi   victoriametrics portal-ui portal-api
 :8080      :3000      :80        :8428         :80      :8000 │
    │          │         │          ▲                        │ ▼
    ▼          │         ▼          │                        │ zabbix-server :10051
postgres ◄─────┘(Zabbix  glpi-      │ writes from:           │   │
 :5432     datasource)  mariadb     │  vmagent               │   ├─► postgres
    ▲                    :3306      │  zabbix-exporter       │   ├─► glpi-webhook :5002 ─► glpi
    │                               │  glpi-exporter         │   └─► rca-service  :5003
    │                               │  zabbix-server         │             │
    └───────── rca-service ─────────┘  (HTTP connector)      │             ▼
               (history + rag DB)                            └────────► ollama :11434
```

**Two Docker networks** (only nginx-proxy publishes 80/443, and zabbix-server publishes 10051):

| Network | Members |
|---------|---------|
| `monitoring-net` | postgres, zabbix-server, zabbix-web, zabbix-web-service, zabbix-agent, rca-service, victoriametrics, grafana, vmagent, zabbix-exporter, zabbix-automation, ollama, customer-portal-ui |
| `helpdesk-net` | glpi, glpi-mariadb |
| **both** (bridges) | glpi-webhook, glpi-exporter, customer-portal-api, nginx-proxy |

GLPI and its MariaDB sit only on `helpdesk-net`. Every Zabbix-side
service that needs GLPI goes through one of the four bridge containers.

---

## 🔌 Who Connects to Whom (Service Connection Map)

Every internal URL below is set in `docker-compose.yml` (environment
variables) and uses Docker DNS names. None of these ports are published
to the host.

| From | To | URL / Address | Protocol | Why |
|------|----|---------------|----------|-----|
| **nginx-proxy** | zabbix-web | `zabbix-web:8080` | HTTP | `/zabbix/` UI |
| **nginx-proxy** | grafana | `grafana:3000` | HTTP | `/grafana/` UI |
| **nginx-proxy** | glpi | `glpi:80` | HTTP | `/glpi`, GLPI assets and `*.php` |
| **nginx-proxy** | victoriametrics | `victoriametrics:8428` | HTTP + basic-auth | `/vm/` UI + PromQL API |
| **nginx-proxy** | customer-portal-ui | `customer-portal-ui:80` | HTTP | `/portal` SPA |
| **nginx-proxy** | customer-portal-api | `customer-portal-api:8000` | HTTP | `/api/` REST |
| **zabbix-server** | postgres | `postgres:5432` (DB `zabbix`) | PostgreSQL | Config, history, trends, events |
| **zabbix-server** | zabbix-web-service | `http://zabbix-web-service:10053/report` | HTTP | Scheduled PDF reports |
| **zabbix-server** | glpi-webhook | `http://glpi-webhook:5002/webhook` | Webhook media type | Problem / recovery / update → GLPI ticket |
| **zabbix-server** | rca-service | `http://rca-service:5003/webhook` | Webhook media type | Trigger an LLM root-cause analysis |
| **zabbix-server** | victoriametrics | `victoriametrics:8428` | HTTP connector | Streams item values (set up in Zabbix UI: *Data collection → Connectors*; not created by `deploy.sh`) |
| **zabbix-web** | postgres / zabbix-server | `postgres:5432`, `zabbix-server:10051` | PostgreSQL / Zabbix | UI data + server status |
| **zabbix-agent** | zabbix-server | `zabbix-server:10051` | Zabbix protocol | Agent checks |
| **glpi** | glpi-mariadb | `glpi-mariadb:3306` (DB `glpi`) | MySQL | All GLPI data |
| **glpi-webhook** | glpi | `http://glpi:80/apirest.php` | GLPI REST | Create / update / close tickets, inventory sync |
| **glpi-webhook** | zabbix-web | `http://zabbix-web:8080/api_jsonrpc.php` | Zabbix JSON-RPC | Host/event details, ack problems |
| **glpi-webhook** | ollama | `http://ollama:11434` | Ollama HTTP | `ticket_classifier.py` AI triage |
| **rca-service** | zabbix-web | `http://zabbix-web:8080/api_jsonrpc.php` | Zabbix JSON-RPC | Read problem, post RCA message on the event |
| **rca-service** | postgres | `postgres:5432` (DB `zabbix` + DB `rag`) | PostgreSQL | History/trends context + pgvector similar-incident search |
| **rca-service** | ollama | `http://ollama:11434` | Ollama HTTP | RCA generation + embeddings |
| **rca-service** | glpi-webhook | `http://glpi-webhook:5002/rca` | HTTP POST | Add the RCA as a private follow-up on the GLPI ticket |
| **customer-portal-api** | zabbix-web | `http://zabbix-web:8080/api_jsonrpc.php` | Zabbix JSON-RPC | Hosts, problems, SLA, incidents |
| **customer-portal-api** | glpi | `http://glpi:80/apirest.php` | GLPI REST | Tickets, ticket SLA |
| **customer-portal-api** | victoriametrics | `http://victoriametrics:8428/api/v1/query`, `/query_range` | PromQL | CPU / RAM / disk / network charts |
| **customer-portal-api** | grafana | `http://grafana:3000/api/health` | HTTP | Health probe only |
| **customer-portal-api** | ollama | `http://ollama:11434` | Ollama HTTP | AI Assistant chat |
| **customer-portal-api** | rca-service | `http://rca-service:5003/rag/search` | HTTP POST | Assistant's `search_knowledge` tool |
| **customer-portal-ui** | customer-portal-api | `/api/*` (same origin, via nginx) | HTTPS | Everything in the SPA (`ui/src/api/client.js`) |
| **grafana** | zabbix-web | `http://zabbix-web:8080/api_jsonrpc.php` | Zabbix JSON-RPC | Zabbix datasource |
| **grafana** | victoriametrics | `http://victoriametrics:8428` | PromQL | VictoriaMetrics datasource |
| **vmagent** | victoriametrics, grafana, vmagent | `:8428/metrics`, `:3000/grafana/metrics`, `:8429/metrics` | Prometheus scrape | Internal service metrics |
| **vmagent** | victoriametrics | `http://victoriametrics:8428/api/v1/write` | Prometheus remote-write | Push scraped metrics |
| **zabbix-exporter** | zabbix-web → victoriametrics | `api_jsonrpc.php` → `/api/v1/import/prometheus` | JSON-RPC → import | Zabbix items → VM (60s) |
| **glpi-exporter** | glpi → victoriametrics | `apirest.php` → `/api/v1/import/prometheus` | REST → import | Ticket stats → VM (30s) |
| **zabbix-automation** | zabbix-web | `http://zabbix-web:8080/api_jsonrpc.php` | Zabbix JSON-RPC | Retention, tags, media types, actions, thresholds |

**Outbound (leaves the server, only if configured in `.env`):**

| From | To | Setting |
|------|----|---------|
| zabbix-server (via `setup_alerting.py`) | SMTP server / Telegram Bot API | `SMTP_*`, `ALERT_EMAIL_TO`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` |
| customer-portal-api | SMTP server | `SMTP_*` |
| customer-portal-api (cron: `send_team_report.py`, `send_full_status_teams.py`) | Microsoft Teams Workflow webhook | `TEAMS_WEBHOOK_URL` |
| grafana (first start) | grafana.com plugin download | `GF_INSTALL_PLUGINS` |
| ollama (one-time `ollama pull`) | ollama.com model registry | — |

---

## 🧭 Where Are the APIs? (Endpoint Reference)

### Public, through nginx-proxy (`https://<SERVER_IP>`)

| Path | Backend | What it is |
|------|---------|------------|
| `/` | — | 301 redirect to `/zabbix/` |
| `/zabbix/` | `zabbix-web:8080` | Zabbix UI. **API:** `https://<IP>/zabbix/api_jsonrpc.php` |
| `/grafana/` | `grafana:3000` | Grafana UI. **API:** `https://<IP>/grafana/api/...` |
| `/glpi` | `glpi:80` | GLPI UI. **API:** `https://<IP>/glpi/apirest.php` (needs `App-Token` + `user_token`) |
| `/vm/` | `victoriametrics:8428` | VictoriaMetrics UI `/vm/vmui/` + **PromQL API** `/vm/api/v1/query`, behind basic-auth (`nginx/.htpasswd-vm`) |
| `/portal` | `customer-portal-ui:80` | Customer portal SPA |
| `/api/` | `customer-portal-api:8000` | Customer portal REST API (JWT). Swagger at `/api/docs` only when `ENABLE_API_DOCS=true` |
| `/health` | nginx itself | Returns `OK` (on both 80 and 443) |
| `:10051` (TCP) | zabbix-server | Zabbix trapper, for agents/proxies outside Docker |

> glpi-webhook (`:5002`), rca-service (`:5003`) and ollama (`:11434`)
> are **not** routed through nginx. They can only be reached from inside
> the Docker networks.

### Customer Portal API (`customer-portal/api/routers/`)

Routes need `Authorization: Bearer <JWT>` from `/api/auth/login`, with
three exceptions: `/api/auth/login`, `/api/reports/download` (signed link
using `tenant_id` + `exp` + `sig`) and `/api/snapshot` (**no auth**,
anyone who can reach `/api/` can open it). `/api/admin/*` needs an admin user.
Data is filtered to the caller's tenant (Zabbix hostgroup / GLPI entity).

| Method | Endpoint | File | Purpose |
|--------|----------|------|---------|
| POST | `/api/auth/login` | `auth.py` | Email + password → JWT |
| GET | `/api/auth/me` | `auth.py` | Current user |
| GET | `/api/dashboard` | `dashboard.py` | Hosts up/down, alerts, tickets, SLA summary |
| GET | `/api/dashboard/nvr`, `/api/dashboard/nvr/pdf` | `dashboard.py` | NVR/camera status (JSON / PDF) |
| GET | `/api/hosts` | `hosts.py` | Host list |
| GET | `/api/incidents`, `/api/incidents/active`, `/api/incidents/rca` | `incidents.py` | Zabbix problems, active problems, RCA groups |
| GET | `/api/tickets`, `/api/tickets/summary` | `tickets.py` | GLPI tickets + counts |
| GET | `/api/metrics/cpu`, `/memory`, `/disk`, `/network` | `metrics.py` | VictoriaMetrics time series |
| GET | `/api/sla`, `/api/sla/export` | `sla.py` | Host uptime SLA (JSON / export) |
| GET | `/api/sla/tickets`, `/api/sla/tickets/export` | `sla.py` | GLPI ticket SLA |
| GET | `/api/reports/generate` | `reports.py` | Branded PDF report |
| GET | `/api/reports/download?tenant_id=&exp=&sig=` | `reports.py` | Signed, expiring PDF link (no JWT) |
| GET | `/api/snapshot` | `snapshot.py` | HTML status snapshot (**public, no auth**) |
| POST | `/api/assistant/chat` | `assistant.py` | AI Assistant (Ollama + tools + RAG) |
| GET/POST/DELETE | `/api/sops`, `/api/sops/categories`, `/api/sops/{id}/download` | `sops.py` | SOP document library |
| GET/POST/PUT/DELETE | `/api/admin/tenants[/{id}]` | `admin.py` | Manage customers (tenants) |
| GET/POST/DELETE | `/api/admin/users[/{id}]` | `admin.py` | Manage portal users |
| GET | `/api/admin/audit-logs` | `admin.py` | Login / download audit trail |
| GET | `/health` | `main.py` | Container healthcheck (internal) |

### glpi-webhook (`zabbix-glpi-integration/webhook_server.py`, internal `:5002`)

| Method | Endpoint | Called by | Purpose |
|--------|----------|-----------|---------|
| POST | `/webhook` | Zabbix media type `zabbix_mediatype_glpi.js` | Main entry: problem / recovery / update |
| POST | `/webhook/problem`, `/webhook/recovery`, `/webhook/update` | manual / alt. media types | Single-event-type variants |
| POST | `/rca` | rca-service | Attach RCA text to the event's GLPI ticket |
| GET | `/stats` | ops | Ticket/dedup statistics |
| GET | `/health` | healthcheck | Liveness |
| GET/POST | `/test` | ops | Connectivity test |

### rca-service (`rca-service/app.py`, internal `:5003`)

| Method | Endpoint | Called by | Purpose |
|--------|----------|-----------|---------|
| POST | `/webhook` | Zabbix media type `zabbix_mediatype_rca.js` | Queue an RCA for a problem event |
| POST | `/rag/search` | customer-portal-api assistant | Semantic search over past incidents + runbooks |
| GET | `/rag/stats` | ops | RAG store size |
| GET | `/health` | healthcheck | Liveness |

### Where each connection is configured

| What | File |
|------|------|
| All internal URLs, ports, networks | `docker-compose.yml` |
| Public routes / reverse proxy | `nginx/nginx.conf` |
| Portal API defaults | `customer-portal/api/config.py` |
| Webhook bridge defaults | `zabbix-glpi-integration/config.py` |
| RCA defaults (incl. `GLPI_RCA_URL`) | `rca-service/config.py` |
| Zabbix → glpi-webhook media type | `scripts/setup_glpi_webhook.py` + `zabbix-glpi-integration/zabbix_mediatype_glpi.js` |
| Zabbix → rca-service media type | `scripts/setup_rca_webhook.py` + `rca-service/zabbix_mediatype_rca.js` |
| Grafana datasources | `grafana/provisioning/datasources/*.yml` |
| vmagent scrape targets | `vmagent/scrape.yml` |
| Host cron jobs (`docker exec` into containers) | `cron/zabbix-stack.cron` |
| Secrets / tokens / passwords | `.env` (template: `.env.example`) |

---

## 🗄️ Databases — How Many & What They Store

This stack has **3 database servers/files you deploy** + **1 time-series store**, holding 6 logical stores:

| # | Database | Engine | Container | Stores |
|---|----------|--------|-----------|--------|
| 1 | **Zabbix DB** | PostgreSQL 15 + TimescaleDB | `zabbix-postgres` | Hosts, items, triggers, events, alerts, history, trends, users |
| 2 | **GLPI DB** | MariaDB 10.11 | `glpi-mariadb` | Tickets, assets, users, entities, SLA rules, ITSM data |
| 3 | **Portal DB** | SQLite (file-based) | *(inside `customer-portal-api`)* | Portal users, tenants, audit logs |
| 4 | **Metrics Store** | VictoriaMetrics (TSDB) | `victoriametrics` | All time-series metrics (CPU, RAM, disk, network, ticket counts) |
| 5 | **RAG DB** (`rag`) | PostgreSQL + pgvector, same server as #1 | `zabbix-postgres` | Embeddings of past incidents + `rag-runbooks/` (user `rag_user`, schema `scripts/rag_schema.sql`) |
| 6 | **Webhook dedup DB** | SQLite | *(inside `glpi-webhook`, `/data/zabbix_glpi.db`)* | Zabbix event ↔ GLPI ticket mapping, dedup cooldown |

### Database Detail

#### 1. PostgreSQL + TimescaleDB — Zabbix
```
Volume:  postgres_data  →  /var/lib/postgresql/data
Port:    5432 (internal only)
User:    zabbix
DB:      zabbix
What's stored:
  - hosts, host groups, templates, items, triggers
  - problem events + acknowledgements
  - history (raw item values)   ← compressed by TimescaleDB hypertables
  - trends (hourly aggregates)  ← compressed
  - users, roles, media types
  - audit log
Retention:  1 year (set by zabbix-automation on deploy)
```

#### 2. MariaDB — GLPI
```
Volume:  glpi_mariadb_data  →  /var/lib/mysql
Port:    3306 (internal only)
User:    glpi
DB:      glpi
What's stored:
  - Tickets (incidents, requests, changes, problems)
  - SLA rules and breach records
  - Assets / CMDB inventory
  - Users, groups, entities (customer isolation)
  - Notifications and email logs
```

#### 3. SQLite — Customer Portal
```
Volume:  portal_data  →  /data/portal.db
What's stored:
  - Tenants  (name, slug, Zabbix hostgroup, GLPI entity ID)
  - Users    (email, hashed password, role, tenant link)
  - AuditLog (who logged in, what they downloaded, IP address)
```

#### 4. VictoriaMetrics — Time-Series Store
```
Volume:  victoriametrics_data  →  /victoria-metrics-data
Port:    8428 (internal; exposed via Nginx /vm/)
Protocol: Prometheus remote-write + PromQL
Retention: 1 year (configured via -retentionPeriod=1y)
What's stored:
  - Zabbix item values (pushed by zabbix-server native connector)
  - Zabbix exporter data (pulled via API → pushed here)
  - GLPI ticket metrics (pushed by glpi-exporter)
  - Internal service metrics: Grafana, vmagent, VictoriaMetrics self
```

---

## 🔄 Data Flow — How Everything Connects

### Flow 1 — Infrastructure Monitoring (Zabbix)
```
Monitored Server / Device
        │
        │  Zabbix Agent / SNMP / ICMP / HTTP check
        ▼
  zabbix-server:10051   ←── collects metrics, evaluates triggers
        │
        ├──── writes history/trends ──────► postgres (TimescaleDB)
        │
        ├──── fires problem event ────────► glpi-webhook
        │                                        │
        │                                        ▼
        │                               creates/updates ticket
        │                                   in GLPI
        │
        └──── streams item values ────────► victoriametrics:8428
               (native connector)              (long-term storage)
```

### Flow 2 — Metrics Pipeline (VictoriaMetrics)
```
  zabbix-server  ──native connector──► victoriametrics
  zabbix-exporter ──API poll──────────►     │
  glpi-exporter   ──API poll──────────►     │
  vmagent ──scrapes──►                      │
    ├── victoriametrics /metrics             │
    ├── grafana /metrics                    │
    └── vmagent /metrics                    │
                                            ▼
                                       grafana reads via PromQL
                                       customer-portal reads via PromQL
```

### Flow 3 — Alert to Ticket (Zabbix → GLPI)
```
Zabbix Problem Triggered
        │
        ├─► Zabbix media type fires HTTP POST
        │         │
        │         ▼
        │   glpi-webhook:5002  (Flask server)
        │         │
        │         ├─► checks if ticket already exists (SQLite dedup DB)
        │         ├─► creates ticket in GLPI via REST API
        │         ├─► updates ticket status when problem resolves
        │         └─► closes ticket when Zabbix problem closes
        │
        └─► GLPI ticket visible in customer portal
```

### Flow 4 — Customer Portal Data Flow
```
Customer Browser
      │  HTTPS
      ▼
nginx-proxy /portal/  ──► customer-portal-ui (React SPA)
nginx-proxy /api/     ──► customer-portal-api (FastAPI)
                               │
                ┌──────────────┼───────────────┐
                ▼              ▼               ▼
          zabbix-web      glpi REST      victoriametrics
          JSON-RPC API    API            PromQL API
                │              │               │
                ▼              ▼               ▼
          hosts/events    tickets/SLA    CPU/RAM/disk
          active problems  statuses      time-series
                │              │               │
                └──────────────┴───────────────┘
                               │
                               ▼
                     customer-portal-api
                     (filters by tenant's
                      hostgroup / entity)
                               │
                               ▼
                     customer sees ONLY
                     their own data ✓
```

### Flow 5 — PDF Report Generation
```
Customer clicks "Download Report"
        │
        ▼
customer-portal-api /api/reports/generate
        │
        ├─► fetch SLA data      ←── zabbix-server events
        ├─► fetch incidents     ←── zabbix-server problems
        ├─► fetch tickets       ←── GLPI REST API
        │
        ▼
  pdf_gen.py (ReportLab)
  generates branded PDF
        │
        ▼
  PDF streamed to browser
  (downloaded instantly, no storage)
```

### Flow 6 — Backup Flow
```
./backup.sh
    │
    ├─[1]── copy config files ──────────► /root/zabbix-backup-*/
    ├─[2]── pg_dump (Zabbix DB) ─────────► zabbix_postgres_backup.sql.gz
    ├─[3]── mysqldump (GLPI DB) ─────────► glpi_mariadb_backup.sql.gz
    ├─[4]── tar Grafana volume ──────────► grafana_data.tar.gz
    ├─[5]── VM snapshot API ─────────────► victoriametrics_data.tar.gz
    │        (consistent, no data loss)
    ├─[6]── tar GLPI files volume ───────► glpi_data.tar.gz
    ├─[7]── docker volume list ──────────► docker_volumes_list.txt
    └─[8]── docker ps / images ──────────► docker_containers.txt
```

---

## 📂 Directory Structure

```
zabbix-stack/
├── docker-compose.yml          ← Main stack definition (19 services, resource-limited)
├── .env                        ← Your secrets (never commit!)
├── .env.example                ← Template — copy this to .env
├── install_docker.sh           ← Installs Docker Engine + Compose v2 plugin (fresh VM only)
├── generate_secrets.sh         ← Fills every blank/default password in .env with a strong random value
├── deploy.sh                   ← One-click deploy script (pre-flight checks secrets first)
├── backup.sh                   ← Full backup (DB + volumes + VM snapshot + portal data, auto-rotated)
├── restore.sh                  ← Restore from backup
├── db_cleanup_180d.sh          ← Purge data older than 180 days (manual, on demand)
├── setup_glpi_api.sh           ← Helper to configure GLPI API tokens
├── PRODUCTION_CHECKLIST.md     ← Pre-deploy checklist + audit history, read this first
│
├── nginx/
│   ├── nginx.conf              ← Reverse proxy config (TLS + routing + /vm/ basic-auth)
│   ├── generate_vm_htpasswd.sh ← Sets the /vm/ (VictoriaMetrics) login — run before first deploy
│   └── ssl/                    ← Place server.crt + server.key here
│
├── grafana/
│   └── provisioning/
│       ├── datasources/        ← Auto-provisioned: Zabbix + VictoriaMetrics
│       └── dashboards/         ← Auto-provisioned dashboards
│
├── vmagent/
│   ├── scrape.yml              ← Which services vmagent scrapes
│   └── relabel.yml             ← Metric relabeling rules
│
├── scripts/                    ← One-shot automation (zabbix-automation container)
│   ├── retention_setup.py      ← Set Zabbix history/trends/events retention to 1 year
│   ├── zabbix_tagger.py        ← Full tagging: host, hostgroup, customer, env, OS, scope, severity
│   ├── event_correlation.py    ← Auto-close duplicate/stale problems (depends on zabbix_tagger's tags)
│   ├── setup_queue_monitoring.py ← Adds a Zabbix item+trigger that alerts if the processing queue backs up
│   ├── setup_alerting.py       ← Wires SMTP/Telegram + a tag/severity-routed Action so problems notify someone
│   ├── setup_trigger_dependencies.py ← Same-host triggers depend on that host's own availability trigger
│   ├── register_host_vm.py     ← Registers the VM this stack runs on as a monitored Zabbix host
│   ├── timescaledb_setup.sql   ← Converts history/trends tables into compressed TimescaleDB hypertables
│   ├── timescaledb_setup.sh    ← Wrapper that runs the .sql above (deploy.sh calls this automatically)
│   └── zbx_client.py           ← Shared Zabbix API client
│
├── host-agent/
│   └── install_host_agent.sh   ← Installs zabbix-agent2 NATIVELY on the VM (outside Docker) -- see "Monitoring the VM itself" below
│
├── glpi-exporter/              ← GLPI ticket stats → VictoriaMetrics
│   ├── exporter.py
│   └── Dockerfile
│
├── zabbix-exporter/            ← Zabbix item values → VictoriaMetrics
│   ├── exporter.py
│   └── Dockerfile
│
├── rca-service/                ← LLM root-cause analysis (Flask :5003, LangGraph + Ollama + RAG)
│   ├── app.py                  ← /webhook, /rag/search, /rag/stats, /health
│   ├── graph.py                ← RCA pipeline, posts result to Zabbix + glpi-webhook /rca
│   ├── rag_indexer.py / rag_store.py ← pgvector index of past incidents + runbooks
│   └── zabbix_mediatype_rca.js ← Zabbix webhook media type
│
├── rag-runbooks/               ← Team runbooks (*.md / *.txt) indexed for RAG
├── host-scripts/               ← Scripts run by host cron (tagging, relabel, RCA correlate, cleanup)
├── cron/zabbix-stack.cron      ← All host cron jobs (backup, sync, triage, Teams reports, RAG index)
│
├── zabbix-glpi-integration/    ← Zabbix → GLPI webhook bridge
│   ├── webhook_server.py       ← Flask webhook server
│   ├── glpi_client.py
│   ├── zabbix_client.py
│   └── Dockerfile
│
└── customer-portal/            ← Customer Reporting Portal
    ├── api/                    ← FastAPI backend
    │   ├── main.py             ← CORS locked to SERVER_IP; Swagger docs off by default
    │   ├── auth.py              ← JWT authentication (bcrypt + PORTAL_SECRET_KEY)
    │   ├── models.py           ← SQLite: users, tenants, audit logs
    │   └── routers/            ← auth, dashboard, hosts, incidents, tickets, metrics, sla, reports, snapshot, assistant, sops, admin
    │   └── services/           ← Zabbix, GLPI, VictoriaMetrics, PDF clients
    └── ui/                     ← React 18 + Vite + Tailwind CSS
        └── src/pages/          ← Login, Dashboard, Incidents, Tickets, Metrics, SLA, Reports, Admin
```

> **Note:** `scripts/auto_tag.py` (an older, simpler tagger) and the orphaned
> `zabbix-glpi-webhook/` directory (an unreferenced duplicate webhook file)
> were removed during the production audit — `zabbix_tagger.py` is the
> superset that replaced `auto_tag.py`, and the real webhook lives in
> `zabbix-glpi-integration/webhook_server.py`.

---

## ⚡ Quick Deploy (Production), manual step-by-step

> The **One-Click Deploy** section at the top does all of this automatically; the steps below explain what happens and how to do it by hand.

### Prerequisites

- Linux server (Ubuntu 22.04 / Rocky Linux 9 recommended)
- Docker Engine ≥ 24.0
- Docker Compose v2 (`docker compose version`)
- Domain or IP address
- Minimum 4 vCPU / 8 GB RAM / 100 GB disk

---

### Step 0 — Install Docker (skip if already installed)

A brand-new VM won't have Docker at all. Check first:
```bash
docker --version && docker compose version
```
If either command says "not found", install Docker Engine + the Compose
**v2** plugin from Docker's official repo (not the older, unmaintained
standalone `docker-compose` v1 that Ubuntu's default repos sometimes ship
— `deploy.sh` still auto-falls-back to v1 if that's all you have, but v2
is the current, supported one):
```bash
sudo ./install_docker.sh
```
(Ubuntu/Debian only — for other distros, follow
[Docker's official install docs](https://docs.docker.com/engine/install/).)

---

### Step 1 — Clone / Copy the Stack

```bash
cd /opt
git clone <your-repo-url> zabbix-stack
# OR copy your zip:
# unzip zabbix-stack.zip -d /opt/zabbix-stack
cd /opt/zabbix-stack
```

---

### Step 2 — Set Up TLS Certificate

```bash
mkdir -p nginx/ssl

# Option A: Self-signed (dev/internal only)
openssl req -x509 -nodes -days 365 -newkey rsa:2048 \
  -keyout nginx/ssl/server.key \
  -out nginx/ssl/server.crt \
  -subj "/CN=your-server-ip"

# Option B: Let's Encrypt (requires a domain)
certbot certonly --standalone -d monitoring.yourdomain.com
cp /etc/letsencrypt/live/monitoring.yourdomain.com/fullchain.pem nginx/ssl/server.crt
cp /etc/letsencrypt/live/monitoring.yourdomain.com/privkey.pem   nginx/ssl/server.key
```

---

### Step 2b — Set Up VictoriaMetrics UI/API Login

`/vm/` (the VictoriaMetrics UI and API, proxied at `https://<IP>/vm/`) is
protected by HTTP basic auth so it isn't wide open on the internet — this
must be set before `deploy.sh` will proceed:

```bash
./nginx/generate_vm_htpasswd.sh
# prompts for a username (default: vmadmin) and password
```

---

### Step 3 — Configure Environment

```bash
cp .env.example .env
nano .env    # (or vim .env) -- at minimum, set SERVER_IP to this server's IP/hostname
```

Then generate strong passwords for everything else in one command instead
of typing them by hand:

```bash
./generate_secrets.sh
```

This fills every blank/default password (`ZABBIX_DB_PASSWORD`,
`GLPI_DB_PASSWORD`, `GLPI_DB_ROOT_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`,
`VM_DELETE_AUTH_KEY`, `PORTAL_SECRET_KEY`, `PORTAL_ADMIN_PASSWORD`) with a
strong random value, and leaves anything you've already customized alone.
Run it **before** the first `docker compose up` / `./deploy.sh` — Postgres
and MariaDB only read these passwords the very first time they initialize
their data volume.

Prefer to fill things in by hand instead? You can — every value in
`.env.example` has a comment explaining it. Just make sure nothing is left
blank; `docker-compose.yml` will refuse to start any service whose
required secret is empty, with a message telling you which one.

Lock the file:
```bash
chmod 600 .env
```

---

### Step 4 — Deploy

```bash
chmod +x deploy.sh
./deploy.sh
```

`deploy.sh` will:
0. **Pre-flight check** — refuses to proceed if any required secret in
   `.env` is still blank, or if `nginx/generate_vm_htpasswd.sh` hasn't
   been run yet (clear message either way, instead of a mid-build failure)
1. Build all custom images
2. Start all services (each with a memory/CPU limit so one runaway
   container can't starve the host)
3. Wait for each service to become healthy
4. Convert Zabbix's history/trends tables into compressed TimescaleDB
   hypertables (`scripts/timescaledb_setup.sh`) — see
   [Performance Tuning](#-performance-tuning-timescaledb--poller-scaling--queue-monitoring) below
5. Run `zabbix-automation` (1-year retention, host/tag automation, event
   correlation, same-host trigger dependencies, alert routing to
   email/Telegram if configured, and Zabbix queue-backup alerting)
6. Print access URLs

**Deploy takes ~5–10 minutes on first run** (image builds + DB init).

---

### Step 5 — First-Time Setup

#### A. Zabbix Initial Login
```
URL:      https://<SERVER_IP>/zabbix/
User:     Admin
Password: (your ZABBIX_PASSWORD from .env)
```
> On first login Zabbix will show the setup wizard — skip it, the DB is already configured.

#### B. GLPI Initial Setup
```
URL:      https://<SERVER_IP>/glpi/
```
GLPI shows a first-run wizard on first visit:
1. Accept license → Select language
2. Database: `glpi-mariadb` / user: `glpi` / pass: your `GLPI_DB_PASSWORD`
3. Create admin account
4. **Enable API:** Administration → General → API → Enable REST API → Create App Token

Then run the helper script:
```bash
./setup_glpi_api.sh
# Enter your GLPI admin credentials when prompted
# Script will write GLPI_APP_TOKEN and GLPI_USER_TOKEN to .env
```

#### C. Connect Zabbix → GLPI (Webhook)
1. Zabbix → Administration → Media Types → Import `zabbix-glpi-integration/zabbix_mediatype_glpi.js`
2. Set webhook URL: `http://glpi-webhook:5002/webhook`

#### D. Customer Portal Login
```
URL:      https://<SERVER_IP>/portal/
Email:    (your PORTAL_ADMIN_EMAIL from .env)
Password: (your PORTAL_ADMIN_PASSWORD from .env)
```
Go to **Admin Panel** to create customer tenants and users.

---

## 🌐 Access URLs

| Service | URL | Default Login |
|---------|-----|---------------|
| **Zabbix** | `https://<IP>/zabbix/` | `Admin` / your `ZABBIX_PASSWORD` |
| **Grafana** | `https://<IP>/grafana/` | `admin` / your `GRAFANA_ADMIN_PASSWORD` |
| **GLPI** | `https://<IP>/glpi/` | `glpi` / your `GLPI_PASSWORD` |
| **Customer Portal** | `https://<IP>/portal/` | your `PORTAL_ADMIN_EMAIL` / `PORTAL_ADMIN_PASSWORD` |
| **VictoriaMetrics** | `https://<IP>/vm/vmui/` | basic-auth login set by `./nginx/generate_vm_htpasswd.sh` |

---

## 🔧 Common Commands

```bash
# View all container statuses
docker compose ps

# Follow logs for a specific service
docker compose logs -f zabbix-server
docker compose logs -f customer-portal-api

# Restart a single service
docker compose restart glpi-webhook

# Rebuild and redeploy a single service
docker compose build customer-portal-api
docker compose up -d customer-portal-api

# Run Zabbix automation manually (retention + tagging)
docker compose run --rm zabbix-automation

# Run the comprehensive tagger
docker compose run --rm zabbix-automation python zabbix_tagger.py

# Dry-run tagger (see what would change)
docker compose run --rm zabbix-automation python zabbix_tagger.py --dry-run

# Stop the entire stack
docker compose down

# Stop + remove volumes (DESTRUCTIVE — deletes all data)
docker compose down -v
```

---

## 💾 Backup & Restore

### Take a Full Backup
```bash
./backup.sh
# Backs up: PostgreSQL DB, MariaDB, Grafana data, VictoriaMetrics snapshot,
#           GLPI files, and customer-portal data (users/tenants)
# Output: /root/zabbix-backup-YYYYMMDD_HHMMSS/
# Old backups beyond BACKUP_RETENTION_DAYS (default 14, set in .env) are
# deleted automatically at the end of every run.
```

### Restore from Backup
```bash
./restore.sh /root/zabbix-backup-20260823_020000
```

### Automate Nightly Backups
```bash
# Add to crontab:
echo "0 2 * * * root /opt/zabbix-stack/backup.sh >> /var/log/zabbix-backup.log 2>&1" \
  | sudo tee /etc/cron.d/zabbix-backup
```

---

## 📊 Customer Reporting Portal

The portal gives each customer a secure, isolated view of **their own** infrastructure.

### Admin Workflow
1. Login to `https://<IP>/portal/` as admin
2. **Admin Panel → Customers → Add Customer**
   - Name: `Acme Corp`
   - Slug: `acme-corp`
   - Zabbix Hostgroup: `Customer-AcmeCorp` *(must exist in Zabbix)*
   - GLPI Entity ID: `1` *(entity ID in GLPI)*
3. **Admin Panel → Users → Add User** → assign to that customer
4. Share the portal URL + credentials with the customer

### What Customers Can See
| Page | Data Source |
|------|-------------|
| Dashboard | Live: hosts UP/DOWN, active alerts, open tickets, SLA % |
| Incidents | Zabbix problems (last 30/90/365 days, filterable) |
| Tickets | GLPI tickets (open, in progress, resolved) |
| Metrics | CPU, RAM, Disk, Network charts (1h to 30d range) |
| SLA Report | Monthly uptime % per host with radial gauge |
| Reports | Download PDF (SLA + incidents + tickets in one report) |

---

## 🔖 Zabbix Auto-Tagging

Run after adding new hosts to ensure proper tagging for the portal's customer isolation:

```bash
# Tag all hosts and triggers
docker compose run --rm zabbix-automation python zabbix_tagger.py

# Just check what would be tagged (safe)
docker compose run --rm zabbix-automation python zabbix_tagger.py --dry-run --summary
```

**Tags automatically applied:**

| Tag | Example Value | Used For |
|-----|---------------|----------|
| `host` | `srv-web-01` | Problem identification |
| `hostgroup` | `Customer-AcmeCorp` | Grouping |
| `customer` | `AcmeCorp` | Portal tenant filtering |
| `env` | `production` | Environment filtering |
| `os` | `linux` | OS filtering in Grafana |
| `scope` | `availability` / `performance` | Alert routing |
| `severity_label` | `disaster` / `high` | Human-readable alerts |

---

## 🖥️ Monitoring the VM Itself (not just the containers)

**Important gap to know about:** the `zabbix-agent` container in this
stack only ever monitors *itself* — it has no access to the VM's real
`/proc`, `/sys`, or disks, so it cannot report the actual machine's real
CPU/RAM/disk/network. Out of the box, **the VM this stack runs on is not
monitored** — only the containers' own tiny, cgroup-limited view of
themselves.

This is deliberate, not an oversight: bind-mounting the host's `/proc`
and `/sys` into a container can silently produce *wrong* numbers
(namespace/cgroup mismatches), which is worse than no monitoring at all.
The correct fix is a real agent, installed natively on the VM:

```bash
# 1. On the VM itself (not inside Docker), as root:
sudo ./host-agent/install_host_agent.sh

# 2. Back in the zabbix-stack directory, register it as a monitored host:
docker compose run --rm zabbix-automation python register_host_vm.py
```

This installs the official `zabbix-agent2` package directly on the OS,
configures it to only accept connections from the Docker bridge subnet
(not the whole internet), and registers the VM in Zabbix linked to the
standard **"Linux by Zabbix agent"** template — real CPU load, real
memory, real disk space and real network interfaces. It shows up in
Grafana/the customer portal the same way any other monitored host does.

If you're running this stack on **multiple VMs** (e.g. Zabbix itself on
one box, monitored infrastructure elsewhere), run
`install_host_agent.sh` on each VM you want visibility into, giving each
one a distinct hostname (`sudo ./host-agent/install_host_agent.sh my-vm-2`).

---

## ⚡ Performance Tuning (TimescaleDB + poller scaling + queue monitoring)

Three production optimizations that `deploy.sh` sets up automatically
(each can also be re-run by hand any time — all are idempotent):

### TimescaleDB hypertables + compression
`./scripts/timescaledb_setup.sh` converts `history*`/`trends*` from plain
tables into TimescaleDB hypertables, partitioned by time, with compression
enabled on older chunks. Without this, the `timescale/timescaledb` image
is just a heavier Postgres — no benefit — and inserts/queries slow down as
the tables grow into the millions of rows. Retention is also enforced at
the chunk level here (dropping whole old chunks is far cheaper than
Zabbix housekeeper's row-by-row deletes at scale); Zabbix's own
housekeeping (`scripts/retention_setup.py`) stays on too as a safety net.

Must run **after** Zabbix has created its schema — `deploy.sh` handles the
ordering; if you ever need to re-run it by hand, do it after the stack is
already up:
```bash
./scripts/timescaledb_setup.sh
```

### Poller/preprocessor scaling
Zabbix's factory defaults (5 pollers, 3 preprocessors, 4 DB syncers...)
are sized for a handful of hosts. `docker-compose.yml` now scales these up
for a medium NOC (~100–300 hosts) via `ZBX_START*` env vars on
`zabbix-server`. If you have a lot more or fewer hosts, override the
relevant ones in `.env` (see the commented block in `.env.example`) —
then watch the queue metric below to see if they're enough.

### Zabbix queue monitoring
`scripts/setup_queue_monitoring.py` adds a `zabbix[queue]` item + trigger
on the built-in "Zabbix server" host, so a backed-up processing queue
(data arriving late because pollers/preprocessors can't keep up) actually
raises a problem instead of silently degrading. Threshold is
`QUEUE_WARN_THRESHOLD` items overdue by `QUEUE_WARN_PERIOD` (defaults:
100 items / 5 minutes) — tune in `.env` if you get false positives/negatives
after scaling pollers up or down.

### Action routing (tags → actual notifications)
`scripts/setup_alerting.py` wires SMTP and/or Telegram media types into
Zabbix and creates one Action, **"Notify: availability & high-severity
problems"**, that fires when a problem carries the `scope=availability`
tag (set automatically by `zabbix_tagger.py` on host-down/unreachable
triggers) **or** its severity is High/Disaster — and sends a message (plus
a recovery message when it clears) to `ALERT_ZABBIX_USER` (default
`Admin`) via whichever channel(s) you configured. Without this, tags only
help with filtering in the UI; this is what makes them actually page
someone.

Opt-in — set either block in `.env` to enable it (leave both blank to skip):
```bash
# Email
SMTP_HOST=smtp.yourprovider.com
SMTP_USER=alerts@yourcompany.com
SMTP_PASSWORD=...
ALERT_EMAIL_TO=oncall@yourcompany.com

# Telegram (simpler — no mail server needed)
TELEGRAM_BOT_TOKEN=123456:ABC-...
TELEGRAM_CHAT_ID=-100123456789
```
Re-run any time after editing `.env`:
```bash
docker compose run --rm zabbix-automation python setup_alerting.py
```

### Trigger dependencies (same-host only)
`scripts/setup_trigger_dependencies.py` makes every other trigger on a
host depend on that **same host's own** availability trigger (the one
tagged `scope=availability`) — so one unreachable host doesn't also fire
"CPU unknown", "disk unknown", "no data" alerts on top of the one real
"host down" problem. This is deliberately same-host-only: a dependency is
never created between different hosts' triggers, so it can never hide a
different host's real problem — that cross-host case (e.g. a switch going
down) is already handled safely by the tag-matched correlation rule in
`scripts/event_correlation.py`.

---

## 🔒 Security Checklist

Enforced automatically (compose refuses to start otherwise, or the audit
already fixed it) — nothing to do:
```
[x] docker-compose.yml refuses to start with any blank DB/admin/portal password
[x] VictoriaMetrics /vm/ endpoint requires HTTP basic auth (nginx.conf)
[x] VictoriaMetrics delete-series endpoint requires -deleteAuthKey
[x] customer-portal-api CORS restricted to SERVER_IP (was wildcard + credentials)
[x] Every container has a memory/CPU limit
[x] Backups rotate automatically (BACKUP_RETENTION_DAYS, default 14 days)
```

Still needs a manual step from you:
```
[ ] Run ./generate_secrets.sh (fills DB/admin/portal passwords)
[ ] Run ./nginx/generate_vm_htpasswd.sh (sets the /vm/ login)
[ ] .env has chmod 600
[ ] Valid TLS certificate installed (not self-signed for production)
[ ] Port 10051 (Zabbix trapper) restricted to monitored subnet only (firewall)
[ ] UFW/firewall: only 22, 80, 443 open to internet
[ ] Change Zabbix Admin password after first login -> update ZABBIX_PASSWORD in .env
[ ] Change GLPI glpi/glpi password after first login -> update GLPI_PASSWORD in .env
[ ] Run ./setup_glpi_api.sh to generate GLPI_APP_TOKEN / GLPI_USER_TOKEN
```

See `PRODUCTION_CHECKLIST.md` for the full audit history behind this list.

---

## 🐛 Troubleshooting

| Problem | Fix |
|---------|-----|
| Container stuck in `starting` | `docker compose logs <service>` to see error |
| GLPI can't connect to MariaDB | Wait 60s after `docker compose up` — MariaDB takes time |
| Zabbix web shows error | `docker compose logs zabbix-server` — usually DB migration in progress |
| Portal API 401 errors | Check `PORTAL_SECRET_KEY` is set in `.env` and matches across redeploys |
| PDF export blank | Check `docker compose logs customer-portal-api` — ReportLab install issue |
| Grafana datasource red | Zabbix/VM not yet healthy — wait and re-test in Grafana UI |
| VictoriaMetrics disk full | Tune `-retentionPeriod` in `docker-compose.yml` |

```bash
# Check health of all containers at once
docker compose ps --format "table {{.Name}}\t{{.Status}}\t{{.Health}}"
```

---

## 📞 Stack Service Ports (Internal — not exposed to host)

| Service | Internal Port |
|---------|--------------|
| Zabbix Server (trapper) | 10051 *(host-exposed)* |
| Zabbix Web | 8080 |
| GLPI | 80 |
| VictoriaMetrics | 8428 |
| Grafana | 3000 |
| Zabbix Web Service | 10053 |
| PostgreSQL | 5432 |
| GLPI MariaDB | 3306 |
| vmagent | 8429 |
| glpi-webhook | 5002 |
| rca-service | 5003 |
| ollama | 11434 |
| customer-portal-api | 8000 |
| customer-portal-ui | 80 |
| Nginx (public) | **80, 443** *(host-exposed)* |

---

*Zabbix 7.4.6 + GLPI 10.0.26 + Grafana 11.3.2 + VictoriaMetrics 1.104 + Ollama 0.40.3. Full connection map: [Who Connects to Whom](#-who-connects-to-whom-service-connection-map)*


---

## 🖥️ Remote access, Patch & Scripts and security (Dec 2026)

| Component | Where | Notes |
|---|---|---|
| **Guacamole** | removed 2026-12-11 | Remote access is Sysnet Central only. Old DB backup kept on the original server only. |
| **Sysnet Central** (MeshCentral) | `meshcentral` service, `/mesh/` | Agent remote desktop/terminal/files with user-consent prompt and 30-day session recording. Config rendered from `meshcentral/config.json.template` |
| **Portal → Remote Desktop** | `ui/src/pages/RemoteDesktop.jsx` | Opens Sysnet Central (the server RDP list and `.rdp` download were removed) |
| **Portal → Patch & Scripts** | `routers/patch.py`, `pages/PatchScripts.jsx` | Script library (Windows/Linux/macOS), approval workflow (author ≠ approver, hash-checked versions), push via the limited `portal-automation` account, results + CSV, audit trail |
| **Portal MFA + lockout** | `api/security.py`, `routers/auth.py` | TOTP for admins (required for Patch & Scripts), 5 failed logins → 15 min lock |
| **Wazuh integration** | `wazuh/custom-rules/`, `wazuh/host-agent-localfile.xml` | Portal security events (`/var/log/sysnet-portal/portal-security.json`) → rules 100400-100414 |

Deployment: `./install.sh` runs `scripts/prepare_remote_access.sh` before start and
`scripts/bootstrap_remote_access.sh` after start (see **DEPLOY.md**). New admin passwords
go to `/root/sysnet-remote-access-credentials.txt`.

Site-specific values to review on a new site: the Guacamole host map in `nginx/nginx.conf`
(`map $arg_h $guac_client`) and `GUAC_CONNECTIONS` in `routers/rdp.py` (connection ids are
created in the Guacamole UI per site).

### Patch & Scripts execution model (Phase 1, Dec 2026)

- Every script runs inside a fixed wrapper on the device: it writes the approved body to a temp file, runs it in a
  child process with a **device-side timeout** (process tree killed), and returns `__SYSNET_RESULT` with the real
  **exit code**, duration and **run-as account**. Status: `success` only when exit code 0 and no `[FAILED]` item;
  `unknown` when no result came back.
- Duplicate protection (409 while the same script is queued/running on a device) and **Cancel** for not-yet-sent devices.
- Output is redacted (passwords, tokens, keys) and removed after `PATCH_OUTPUT_RETENTION_DAYS` (default 180).
- New admins can only be created from an MFA session; approvers must have MFA and an account older than 24 h.
- Rotate the Sysnet Central automation token: `sudo scripts/rotate_mesh_token.sh` (90-day expiry, old tokens deleted).

## Security scans (daily)

| Scan | Tool | When | Output |
|---|---|---|---|
| DAST (passive, no attack payloads) | OWASP ZAP baseline, `scripts/dast_scan.sh` | 02:30, `/etc/cron.d/sysnet-dast` | Portal Dashboard (admins, last card); full report `/var/lib/sysnet-dast/` |
| Container + config (SAST/SCA) | Trivy, `scripts/trivy_scan.sh` | 03:00, `/etc/cron.d/sysnet-trivy` | `/var/log/sysnet-portal/trivy-latest.json`, API `/api/security/trivy` (not shown on the Dashboard) |

Both are installed by `install.sh`; the ZAP and Trivy images are pulled on the first run.
