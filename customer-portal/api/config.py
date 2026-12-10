from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    # App
    SECRET_KEY: str = "change-me-in-production-32-chars-min"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480  # 8 hours
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    # Database (SQLite for portal user/tenant data)
    DATABASE_URL: str = "sqlite+aiosqlite:////data/portal.db"

    # Zabbix
    ZABBIX_URL: str = "http://zabbix-web:8080/api_jsonrpc.php"
    ZABBIX_USER: str = "Admin"
    ZABBIX_PASSWORD: str = "zabbix"

    # GLPI
    GLPI_URL: str = "http://glpi:80/apirest.php"
    GLPI_APP_TOKEN: str = ""
    GLPI_USER_TOKEN: str = ""
    GLPI_USER: str = "glpi"
    GLPI_PASSWORD: str = "glpi"

    # VictoriaMetrics
    VM_URL: str = "http://victoriametrics:8428"

    # Grafana (used only for the Dashboard's "Application Overview" self-health panel)
    GRAFANA_URL: str = "http://grafana:3000"

    # ── Resource Utilization PromQL queries ─────────────────────────────────
    # zabbix-exporter republishes every Zabbix item into VictoriaMetrics as
    # "zabbix_<sanitized item key>" labeled host="<technical hostname>" (see
    # zabbix-exporter/exporter.py's sanitize_metric_name()). The defaults
    # below match the item keys in Zabbix's official "Linux by Zabbix agent"
    # template. If your hosts use different templates/item keys, override
    # these in .env instead of editing code -- "$host" is replaced with a
    # host-label regex filter at query time.
    #
    # *_INSTANT variants are used for the Dashboard's single "right now"
    # gauges; the non-INSTANT ones are range queries for the Metrics page
    # history charts (identical PromQL works for both here, kept separate
    # so you can tune them independently, e.g. a wider host filter for the
    # dashboard-wide average vs. the Metrics page's single-host chart).
    VM_QUERY_CPU: str = 'zabbix_system_cpu_util{host=~"$host"}'
    VM_QUERY_CPU_INSTANT: str = 'zabbix_system_cpu_util{host=~"$host"}'

    # NOTE (fixed 2026-08-28): "utilization" is the minority item key variant
    # (2 hosts) -- most hosts' "Linux/Windows by Zabbix agent" template uses
    # "util" instead (15 hosts). A host only ever reports one or the other,
    # so matching both is safe -- never both for the same host.
    VM_QUERY_MEMORY: str = '{__name__=~"zabbix_vm_memory_util|zabbix_vm_memory_utilization", host=~"$host"}'
    VM_QUERY_MEMORY_INSTANT: str = '{__name__=~"zabbix_vm_memory_util|zabbix_vm_memory_utilization", host=~"$host"}'

    # NOTE (fixed 2026-08-28): "vfs.fs.size[...]" (a single fixed mountpoint)
    # never existed in this stack's data -- disk usage comes from Zabbix's
    # per-filesystem LLD discovery instead, keyed per-mountpoint:
    # "vfs.fs.dependent.size[/,pused]" on Linux (no drive-letter suffix) or
    # "vfs.fs.dependent.size[C:,pused]" on Windows. Matches the *primary*
    # filesystem only (root on Linux, C: on Windows) -- a host only reports
    # one of these two metric names, never both, so this is safe to combine.
    # Secondary drives (D:, E:, ...) aren't included in this single "overall
    # disk usage" figure.
    VM_QUERY_DISK: str = '{__name__=~"zabbix_vfs_fs_dependent_size_pused|zabbix_vfs_fs_dependent_size_c:_pused", host=~"$host"}'
    VM_QUERY_DISK_INSTANT: str = '{__name__=~"zabbix_vfs_fs_dependent_size_pused|zabbix_vfs_fs_dependent_size_c:_pused", host=~"$host"}'

    # Network has no single standard item key across templates (usually
    # per-interface via LLD), so this defaults to matching ANY item whose
    # sanitized key starts with "net_if_in" -- adjust to your actual
    # interface item key for a meaningful number.
    #
    # NOTE: "net_if_in.*" alone also matches sibling metrics on the SAME
    # interface that are NOT a byte rate -- _dropped/_errors packet counts,
    # duplex/status/type/speed codes -- and averaging those in with the real
    # octet counters produced a nonsense six-figure "percent" on the
    # dashboard gauge. Narrowed to just the byte-rate item families
    # (ifhcinoctets, and the plain "eth0"/"ens3"-style keys Linux hosts use)
    # and converted bytes/sec -> Mbps; see ResourceGauge unit="Mbps" below,
    # this is deliberately NOT rendered as a 0-100% gauge like CPU/Memory/Disk.
    # "sum by (host)" for the per-host range series (Metrics page charts one
    # line per host -- see metrics.py's _parse_series, which reads the
    # "host" label back off each returned series), plain "sum" for the
    # instant gauge (Dashboard's single overall figure).
    VM_QUERY_NETWORK: str = 'sum by (host) ({__name__=~"zabbix_net_if_in_ifhcinoctets_.*|zabbix_net_if_in_eth0|zabbix_net_if_in_ens3", host=~"$host"}) * 8 / 1e6'
    VM_QUERY_NETWORK_INSTANT: str = 'sum({__name__=~"zabbix_net_if_in_ifhcinoctets_.*|zabbix_net_if_in_eth0|zabbix_net_if_in_ens3", host=~"$host"}) * 8 / 1e6'

    # AI Assistant (LangGraph agent on a local Ollama model -- see
    # routers/assistant.py). CPU-only box, so a small model: qwen2.5 3B Q4
    # uses ~2.2GB RAM and handled tool-calling correctly in the 2026-10-11
    # dry run. LLM_ENABLED=false turns the endpoint off (503).
    LLM_ENABLED: bool = True
    OLLAMA_URL: str = "http://ollama:11434"
    LLM_MODEL: str = "qwen2.5:3b-instruct-q4_K_M"
    LLM_NUM_CTX: int = 4096
    # Portal assistant only (RCA/report summaries keep LLM_MODEL). Its data tools
    # are return_direct, so this model only picks the tool: qwen2.5 1.5B picked
    # 8/8 right in the 2026-12-03 test, ~2x faster than 3B on this CPU.
    # Blank = LLM_MODEL.
    ASSISTANT_LLM_MODEL: str = ""
    # Seconds a chat waits for the single CPU model slot before getting
    # "busy" -- Ollama only runs one generation at a time on this box.
    LLM_QUEUE_WAIT_SECONDS: int = 20
    # AI-written "Executive summary" paragraph on PDF reports and the Teams
    # report card (services/llm.py). Max seconds a report waits for it
    # before going out without it.
    LLM_REPORT_SUMMARY: bool = True
    LLM_REPORT_TIMEOUT_SECONDS: int = 120
    # RAG search endpoint of rca-service (owner of the pgvector knowledge
    # store), used by the assistant's search_knowledge tool. Blank = tool off.
    RAG_SEARCH_URL: str = "http://rca-service:5003/rag/search"
    # rca-service's redacted SearXNG search, for the admin-only web_search
    # tool. Blank removes the tool.
    WEB_SEARCH_URL: str = "http://rca-service:5003/web/search"

    # SMTP (optional - for scheduled reports)
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_FROM: str = "noreply@monitoring.local"

    # Portal admin bootstrap
    PORTAL_ADMIN_EMAIL: str = "admin@monitoring.local"
    PORTAL_ADMIN_PASSWORD: str = "admin"
    PORTAL_COMPANY_NAME: str = "Monitoring Portal"

    # Public hostname/IP the portal is served on (used to build the CORS
    # allow-list -- see main.py). Added by production audit: this used to
    # be allow_origins=["*"] + allow_credentials=True, which lets ANY
    # website make authenticated requests on a logged-in user's behalf.
    SERVER_IP: str = "localhost"

    class Config:
        env_file = ".env"
        extra = "ignore"


settings = Settings()
