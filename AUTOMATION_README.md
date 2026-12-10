# Naye additions - Zabbix Stack Automation

Yeh cheezein add ki gayi hain (existing stack already Grafana + VictoriaMetrics +
Zabbix + GLPI ke saath achhi tarah setup tha, us par build kiya hai):

## 1. One-click deploy: `./deploy.sh`
- Poora stack `docker compose up -d --build` karta hai
- Postgres/Zabbix-web/Grafana ke healthy hone ka wait karta hai
- Automation chalata hai (retention + auto-tag + event correlation)
- Aakhir mein saare access URLs print karta hai

```bash
cd zabbix-stack
./deploy.sh
```

## 2. Database retention = 1 year: `scripts/retention_setup.py`
- Zabbix API (`housekeeping.update`) se history/trends/events sab 365 din pe set
  karta hai, `global override ON` ke saath (taaki koi bhi item-level setting isse
  override na kar sake).
- VictoriaMetrics ka `-retentionPeriod` bhi `docker-compose.yml` mein `1y` set kar
  diya hai.
- Days customize karne ke liye `.env` mein add karo:
  `HISTORY_RETENTION_DAYS`, `TRENDS_RETENTION_DAYS`, `EVENTS_RETENTION_DAYS`
  (default sab 365).

## 3. Grafana <-> VictoriaMetrics connection
Yeh pehle se hi provisioned tha (`grafana/provisioning/datasources/victoriametrics.yml`,
uid `victoriametrics`, default datasource) — maine sirf confirm/verify kiya, kuch
naya banane ki zaroorat nahi thi. Zabbix datasource bhi already provisioned hai.
Dashboards (`grafana/provisioning/dashboards/json/*.json`) already VictoriaMetrics
se live data khींchte hain — jaise `zabbix-all-metrics.json` mein `$host`/`$metric`
variables se Zabbix ka koi bhi item automatically Grafana mein dikh jata hai, bina
kisi manual panel banaye.

## 4. Automatic tagging: `scripts/auto_tag.py`
- Har host par tag lagata hai: `host:<technical-name>`
- Har host ke group ke hisaab se tag: `hostgroup:<group-name>`
- "Unreachable / not available / ping down / no data" jaisi availability
  triggers par tag: `scope:availability`
- Idempotent hai (safe re-run), naye hosts/triggers add hone par bhi automatically
  tag laga dega agar cron/deploy.sh se chalate raho.

## 5. Event correlation ("correction" script): `scripts/event_correlation.py`
Aapne confirm kiya tha — duplicate/purane problems auto-close/correlate karne wala.
Ab 8 rules banata hai (pehle sirf 1 thi):

1. **"Auto-close: host-down suppresses other problems"** (original, unchanged)
   - Jab kisi host par "host unreachable/agent unavailable" type problem (`scope:availability`)
     fire hoti hai, to us hi host (`host` tag match) ke baaki saare open problems
     automatically close ho jate hain — kyunki host down hai to baaki alerts sirf
     noise hain.

2-8. **7 naye granular rules** (NOC ki "Event Correlation Rules" requirement se) —
   Interface, Network, SNMP, Performance, Service, Storage, VPN. Har ek: same
   `corr_scope` + same `corr_key` tag wale do events mein se purana wala
   auto-close ho jata hai jab naya wala fire hota hai. Dono tags
   `scripts/zabbix_tagger.py` lagata hai (naye functions:
   `tag_correlation_scopes()` regular triggers ke liye, aur
   `tag_lld_correlation_prototypes()` LLD/discovered triggers — jaise per-port
   Interface ya per-filesystem Storage triggers — ke liye, kyunki discovered
   trigger *instance* par tag.update reject ho jata hai; isliye prototype par
   `{#IFNAME}`/`{#FSNAME}` LLD macro ke saath tag lagaya, Zabbix khud resolve
   kar deta hai per-instance):

   | Rule | `corr_key` (jo match hona chahiye) |
   |---|---|
   | Interface | host + interface naam (`{#IFNAME}` se, e.g. `SRV-DIST-SWITCH:gi5`) |
   | Network | site (`Location/<naam>` hostgroup se) — poore site ka connectivity outage ek hi alert mein collapse hoga |
   | SNMP | site + device class (`site:switch`, `site:firewall`, ...) |
   | Performance | host + metric bucket (cpu/memory/disk_io/latency/bandwidth) |
   | Service | host + service naam (Apache/MySQL/IIS/...) |
   | Storage | host + filesystem (`{#FSNAME}` se) |
   | VPN | Interface rule ka hi subset — jab `corr_key` mein tun/ipsec/ppp/wg/gre/vxlan jaisa tunnel naam ho (Zabbix VPN tunnel interfaces ko normal ports ki tarah hi discover karta hai, isliye alag tag nahi — ek "contains" condition se filter kiya) |

   Network/SNMP sirf un hosts par lagte hain jo kisi `Location/*` hostgroup mein
   hain (branch devices — CCTV, switches, APs). Datacenter/server hosts (jinka
   koi "site" nahi hai) in do rules mein skip ho jate hain — safe hai, bas woh
   site-level correlation mein participate nahi karte.

- Zabbix ke native Event Correlation feature (Data collection > Event correlation)
  se saari 8 rules dikh jayengi Zabbix UI mein.

## 6. Manual 180-day cleanup: `./db_cleanup_180d.sh`
- **Automatically kabhi nahi chalta** — sirf jab aap manually run karo.
- Zabbix Postgres ki history/trends tables se 180 din se purana data delete karta
  hai (VACUUM bhi karta hai disk space wapas lene ke liye).
- VictoriaMetrics se bhi 180 din se purana data delete karta hai.
- Din customize: `./db_cleanup_180d.sh 90` (90 din ke liye chalayega)

Note: yeh 1-year retention (auto) se alag hai — retention background mein
1 saal tak data rakhta hai apne aap; yeh script on-demand aur bhi jyada
purana (180 din) data turant clean karta hai jab aap chaho.

## 7. RCA (Root Cause Analysis): `rca-service/` + `scripts/setup_rca_webhook.py`
- Naya problem fire hote hi (severity Average ya usse zyada), Zabbix ek webhook
  call karta hai `rca-service` container ko (LangChain + LangGraph pipeline).
- Pipeline Zabbix API se trigger/host/item details leta hai, Zabbix ke apne
  Postgres (TimescaleDB) se us item ki recent history aur is trigger ke past
  7 din ke occurrences khींchta hai, phir local **Ollama** container ke model
  (portal assistant wala hi `LLM_MODEL`, default `qwen2.5:3b-instruct-q4_K_M`)
  ko de kar root cause, confidence, aur recommended action generate karwata
  hai. Koi bahar ki API / key nahi -- data server se bahar nahi jata.
  (2026-10-11 tak Groq `openai/gpt-oss-20b` tha; rollback:
  `rca-service.bak-2026-10-11-groq/` + `docker-compose.yml.bak-2026-10-11-groq`.)
- CPU par ek RCA 30-80s leta hai (Zabbix webhook timeout 30s), isliye webhook
  turant `202 queued` deta hai aur RCA background mein **ek-ek karke** chalta
  hai (`RCA_QUEUE_MAX`, default 50; full hone par skip + log). Ollama ka ek hi
  slot portal assistant ke saath share hota hai -- RCA chal raha ho to
  assistant ka jawab utna late aata hai.
- Result Zabbix API (`event.acknowledge`, `action=4` = sirf message add, koi
  auto-ack/close nahi) se wapas us problem ke event par likh diya jata hai —
  isliye ye seedha **Zabbix ke apne GUI** mein dikhta hai: Monitoring > Problems
  > problem pe click karo > Messages tab.
- Setup: koi key nahi chahiye -- `./deploy.sh` ya
  `docker compose run --rm zabbix-automation` webhook wire kar deta hai.
  Band karna ho to `.env` mein `RCA_ENABLED=false` (tab `setup_rca_webhook.py`
  skip karta hai; pehle se bana Zabbix action UI se disable karo).
- GLPI ticketing se independent hai — GLPI ticket bhi banega (agar wo configured
  hai) aur RCA message bhi Zabbix mein dikhega, dono parallel chalte hain.

## 8. Alert quality improvements (NOC "Alert Improvement" spec): `scripts/setup_alerting.py`, `scripts/setup_sustained_conditions.py`, `scripts/analyze_alert_noise.py`

NOC ne `alertimprove` requirements file mein 11 points diye the. Zyada tar already
upar (#5 event correlation, recovery notifications, maintenance suppression) cover
ho rahe the -- yeh teen naye pieces baaki bache hue points ke liye:

**a) Severity-tiered repeat notifications** (`setup_alerting.py`, updated)
- Pehle sirf EK action tha ("Notify: availability & high-severity problems") jo
  ek baar notify karta tha, repeat nahi karta tha.
- Ab do actions hain, alag repeat cadence ke saath (jo NOC ne maanga tha):
  - **"Notify: Critical problems (repeat every 15m)"** -- High/Disaster severity
    YA `scope:availability` tag (host down hamesha critical hai, uski apni
    trigger severity kuch bhi ho) -- har 15 minute repeat, jab tak resolve na ho.
  - **"Notify: Warning problems (repeat every 60m)"** -- Warning/Average severity
    -- har 60 minute repeat, jab tak resolve na ho.
- Dono mein `pause_suppressed=1` (maintenance window mein suppress) aur recovery
  message already the, unchanged rakhe.
- Purana single action delete ho jata hai automatically (naam se match karke) jab
  yeh script chalta hai, taaki double-notify na ho.
- Repeat interval customize karne ke liye `.env`: `ALERT_WARNING_REPEAT_MIN` (default
  60), `ALERT_CRITICAL_REPEAT_MIN` (default 15).

**b) Sustained-condition + threshold review** (`scripts/setup_sustained_conditions.py`, naya)
- CPU/Disk/Temperature triggers jo instant reading par fire karte the (`last(...)>X`)
  unko rewrite karta hai `min(/host/key,5m)>X` mein -- matlab threshold poore 5 minute
  tak breach rehna chahiye, ek spike se alert nahi fatega.
- Jo triggers already koi time-window use kar rahe hain (avg/min/max ke saath period),
  unko touch nahi karta -- bas review report mein "OK (already sustained)" dikhata hai.
- Jo trigger expression samajh mein nahi aaya (multi-function/unusual), usko silently
  nahi badalta -- "NEEDS MANUAL REVIEW" flag karta hai, kyunki blind regex rewrite se
  live trigger toot sakta hai.
- Aakhir mein ek threshold-review table print karta hai (host, trigger, severity,
  window, threshold value) -- NOC ke liye ek jagah sab CPU/Disk/Temp thresholds
  dekhne ke liye, bina har host individually khole.
- Window customize: `.env` mein `SUSTAINED_WINDOW` (default `5m`).
- deploy.sh automation chain mein already wired hai (idempotent, safe re-run).

**c) 30-day noisy-alert analysis** (`scripts/analyze_alert_noise.py`, naya)
- Last 30 din ke saare PROBLEM events khींchta hai, (host + trigger) ke hisaab se
  group karta hai, aur top noisiest alerts print karta hai -- kitni baar fire hua,
  total kitna time problem-state mein raha, average duration per fire, severity.
- **Report-only hai -- Zabbix mein kuch bhi change nahi karta**, isliye `db_cleanup_180d.sh`
  ki tarah deploy.sh chain mein NAHI hai. Manually chalao:
  ```bash
  docker compose run --rm zabbix-automation python analyze_alert_noise.py
  ```
- >=10 baar fire hone wale alerts ko highlight karta hai as "flapping" candidates --
  yeh woh alerts hain jo event correlation, sustained window, ya threshold-fix ke liye
  sabse zyada worth hain.
- Window/row-count customize: `.env` mein `ANALYZE_DAYS` (default 30), `ANALYZE_TOP_N`
  (default 20).

## 9. Sophos firewall monitoring: `scripts/setup_sophos_firewall.py`
Pehle dono Sophos XGS firewalls par sirf "Network Generic Device by SNMP"
template laga tha -- usse sirf ping, interface counters aur uptime aata tha.
Isliye Grafana "Firewall Monitoring" dashboard mein CPU/Memory/Disk/VPN kuch
nahi dikhta tha.
- Template "Sophos XGS by SNMP (custom)" banata hai: CPU (hrProcessorLoad
  average), Memory/Swap/Disk %, live users, firmware, har subscription ka
  licence status + expiry, aur IPsec VPN discovery (har tunnel ka status /
  activated). Sab OIDs dono firewalls par snmpwalk se verify kiye gaye.
- sysObjectID `.1.3.6.1.4.1.2604.5` (Sophos SFOS) wale har host se link karta hai.
- Koi trigger nahi banata (sirf data) -- alerting alag se decide karna hai.
- deploy.sh chain mein wired hai; manually:
  `docker compose run --rm zabbix-automation python setup_sophos_firewall.py`
- Grafana dashboard (uid `firewall-monitoring-vm`) ka source:
  `grafana/ui-dashboards/firewall-monitoring-vm.json` (UI-managed, provisioned
  nahi). Purana version: `grafana/_backup-dashboards-2026-09-25/`.

## 10. ISP / WAN link monitoring: `scripts/setup_isp_monitoring.py` + portal dashboard
NOC ki `isp` requirements file ke saare points -- Zabbix alerting + customer
portal ke main Dashboard par "ISP / WAN Link Monitoring" card.
- **Zabbix (script)** -- har WAN port (FW1 PortA1/PortA2, FW2 Port1) par:
  - `<link> (<port>): No traffic for 5m` (Average) -- interface UP hai lekin
    RX aur TX dono poore 5 minute `{$WAN.NOTRAFFIC.BPS}` (1000 bps) se neeche.
  - `<link> (<port>): High utilization` (Warning) -- download ya upload 5 min
    tak `{$WAN.UTIL.WARN}` (80%) of contracted bandwidth se upar.
  - Host "ISP Internet Reachability" (group "ISP Monitoring") -- Zabbix server
    se 8.8.8.8 + 1.1.1.1 ICMP; dono 3 checks tak down = "Internet unreachable
    from HO" (High).
  - Link down / error rate triggers pehle se generic SNMP template de raha hai.
- **Contracted ISP bandwidth set karo** (utilization % aur alert iske bina
  inert hai): Zabbix UI > Data collection > Hosts > firewall > Macros >
  `{$WAN.CAPACITY.MBPS:"PortA1"}` = plan speed in Mbps. Portal wahi macro
  padhta hai, redeploy ki zarurat nahi. Tab tak portal port speed use karta
  hai (agar SNMP de raha ho) ya "Set ISP bandwidth" dikhata hai.
- **Portal card** -- per link: status (Up/Down/No Traffic), download/upload +
  last 1 hour sparkline, utilization bar, errors/discards (pkt/s), latency/loss,
  aur upar internet reachability chips. Code: `customer-portal/api/services/zabbix.py`
  (`get_wan_links`, `get_internet_checks`, `WAN_LINKS_CONFIG`) +
  `ui/src/pages/Dashboard.jsx`. Naya WAN port add karna ho to
  `WAN_LINKS_CONFIG` aur script ka `WAN_PORTS` dono update karo.
- deploy.sh chain mein wired hai; manually:
  `docker compose run --rm zabbix-automation python setup_isp_monitoring.py`

## 11. Server thresholds + 30-min sustained alerts: `scripts/setup_thresholds.py`
Windows + Linux agent wale saare servers (abhi 19) par CPU / Memory / Disk ke
3-level thresholds:

| Resource | Warning | Critical | Disaster |
|---|---|---|---|
| CPU    | 80% | 90% | 95% |
| Memory | 75% | 85% | 90% |
| Disk   | 85% | 90% | 95% |

- Problem tabhi khulta hai jab **pure 30 minute** har sample threshold ke upar
  ho (`min(item,30m)>=X`) -- ek spike (backup, AV scan, patching) se alert
  nahi aata. Pehle Windows CPU ek hi sample (`last()`) aur memory 3 minute
  par fire hota tha -- ek host ka memory trigger 16 din mein 4,000+ baar.
- Resolve tab hota hai jab value **10 minute** lagaatar neeche rahe -- ek dip
  se ticket close hoke 30 min baad dobara nahi khulta.
- Severity: Warning -> Zabbix **Average**, Critical -> **High**, Disaster ->
  **Disaster**. (Warning ko Zabbix "Warning" nahi diya, kyunki GLPI/RCA/admin
  actions sirf >= Average par chalte hain.)
- Dependency Warning -> Critical -> Disaster: 96% CPU par ek hi (Disaster)
  problem dikhega, teen nahi.
- Values **global macros** hain (`{$THR.CPU.WARN}`, `{$THR.SUSTAIN}`, ...):
  Administration > Macros mein badlo, ya kisi ek server ke liye host macro
  se override karo (jaise DB server par `{$THR.MEMORY.WARN}` = 90).
- Purane triggers adopt karke update kiye (same triggerid, history/GLPI link
  safe); Linux par missing levels naye bane. Disk LLD prototypes par hai, to
  har drive/mount ko milta hai (discovered triggers 1h heartbeat par update
  hote hain).
- `.env`: `THRESHOLD_CPU`, `THRESHOLD_MEMORY`, `THRESHOLD_DISK`
  (warning,critical,disaster), `THRESHOLD_SUSTAIN` (30m), `THRESHOLD_RECOVER` (10m).
- deploy.sh chain mein wired hai; manually:
  `docker compose run --rm zabbix-automation python setup_thresholds.py [--dry-run]`
- SNMP devices, VMware, QNAP, Sophos, Dell iDRAC ke apne templates hain -- is
  script se touch nahi hote.

## 12. CCTV/NVR monitoring over ISAPI: `scripts/setup_nvr_isapi.py`
NVR ka SNMP sirf system info deta hai, isliye Hikvision ISAPI (HTTP, digest
auth) se template **"Hikvision NVR by ISAPI"**:

| Kya | Item | Alert |
|---|---|---|
| NVR online | uptime (1m) | ISAPI se 10 min jawab nahi -> High; uptime < 10 min -> "Restarted" (Warning) |
| CPU / Memory | % (1m) | `{$THR.CPU.WARN}` / `{$THR.MEMORY.WARN}` par 30 min sustained -> Average |
| Camera online/offline | har channel (LLD) | 10 min offline -> Average |
| Recording status | har channel (LLD) | camera online lekin 30 min se record nahi -> High |
| HDD health | har HDD status (5m) | `ok`/`idle` ke alawa kuch bhi, 2 poll -> High |
| HDD utilization | capacity / free / % | **alert nahi** -- overwrite mode mein 100% normal hai |
| Model / serial / firmware | host inventory mein | -- |

- NVR par ek user banao, **Remote: Log Search/Interrogate Working Status**
  tick karke (yahi permission `/ISAPI/System/workingstatus` ke liye chahiye).
- `.env`: `NVR_ISAPI_HOSTS` (Zabbix host names, comma se), `NVR_ISAPI_USER`,
  `NVR_ISAPI_PASSWORD`, `NVR_ISAPI_PORT`. Password Zabbix mein **secret**
  host macro banta hai; NVR ka IP host ke apne interface se liya jata hai.
- Naya branch NVR add karna: us NVR par wahi user banao, host name
  `NVR_ISAPI_HOSTS` mein jodo, script dobara chalao. (Branch NVR ka port 80
  Zabbix server se reachable hona chahiye.)
- Jo channel jaan-bujh kar record nahi hota: us host par macro
  `{$NVR.RECORD.CHECK:"<channel no>"}` = 0.
- Timing macros (template par): `{$NVR.NODATA.PERIOD}` 10m,
  `{$NVR.CAMERA.OFFLINE.PERIOD}` 10m, `{$NVR.RECORD.PERIOD}` 30m.
- Abhi live: **PATNA CCTV** (DS-7608NI-Q1, 7 camera, 1x 4TB HDD).
- deploy.sh chain mein wired hai; manually:
  `docker compose run --rm zabbix-automation python setup_nvr_isapi.py [--dry-run]`

## 13. Network map: `scripts/setup_network_map.py`
Monitoring > Maps > **"Sysnet Network Overview"** -- saare 65 hosts, zones mein:
Internet + ISP reachability, 2 Sophos firewall, HO LAN/Wi-Fi/CCTV
(172.16.21.x), HO server network (172.16.16.x), branch NVRs, websites,
aur saare servers/VMs (IP order mein).
- Switches par LLDP/CDP data nahi hai, isliye yeh **logical** map hai (subnet
  + naming se). Solid line = firewall uplink; **dashed** = switch-to-switch
  link jo naam/subnet se andaaza lagaya -- site par verify karo aur galat ho
  to script ke `LINKS` mein theek karo.
- Har link downstream device ke availability trigger (ICMP/SNMP/agent) se
  juda hai: device down hote hi link **laal/bold**. Icons par Average+
  problems dikhte hain.
- Naya host add hua to script dobara chalao -- unknown hosts servers zone mein
  aa jaate hain. Script map ko **replace** karta hai (UI ke manual edits
  mit jaate hain), isliye deploy chain mein nahi hai:
  `docker compose run --rm zabbix-automation python setup_network_map.py`

## 14. Alert noise: parent-child dependencies + 5-min mail delay
`scripts/setup_topology_dependencies.py` + `scripts/setup_mail_policy.py`
(dono deploy chain mein).

**Parent-child (topology):** Zabbix Oracle Cloud mein hai; HO ke saare
172.16.x devices ek hi site-to-site VPN se aate hain, branch NVRs/websites
Internet se.
```
ISP Internet Reachability
 ├── branch NVRs, public websites
 └── HO Site Link (VPN)   (naya synthetic host: FW1 + CORE SWITCH + SRV-CORE-SWITCH ko ping;
      │                    problem tabhi jab teeno 3 checks tak chup)
      ├── Sophos FW1/FW2, 172.16.15.x servers, HO CCTV
      ├── CORE SWITCH      -> baaki saare 172.16.21.x (APs, dist switches)
      └── SRV-CORE-SWITCH  -> baaki saare 172.16.16.x (CET switches, ESXi, NAS, racks)
```
Sirf availability triggers (ICMP/SNMP/agent/hypervisor/ISAPI) parent se
jude hain. VPN gira to **ek** Disaster problem, 45 nahi. Yeh global event
correlation ki jagah hai (woh band hai -- section 5 / `event_correlation.py`).

**Availability signal fixes:** ESXi "Hypervisor is down" ab 3 lagatar ping
fail par (pehle 1 par -- VPN par ~40% ping loss se ~100 flap/din). Sophos FW2
par ICMP triggers band (us interface par ~50% ping drop, SNMP 100% up) --
FW2 ki availability "No SNMP data collection" se.

**Mail delay:** "Report problems to Zabbix administrators" ab mail tabhi
bhejta hai jab problem **5 min** tak khuli rahe (`ALERT_MAIL_DELAY`). Chhote
flaps dashboard/GLPI mein dikhte hain, par koi problem/recovery mail nahi.

## 15. Portal AI Assistant: `customer-portal/api/routers/assistant.py` + `ollama` service
Customer portal mein naya page **AI Assistant** (sidebar, `/portal/assistant`) --
customer English/Hindi/Hinglish mein sawaal puchh sakta hai ("kitne CCTV down
hai?", "DB01 healthy hai?") aur jawab live Zabbix data se aata hai.
- **Model:** `qwen2.5:3b-instruct-q4_K_M` local **Ollama** container (`ollama`)
  mein, CPU par. ~2.2 GB RAM, limit `mem_limit: 4g`, `cpus: 6`. Koi port
  bahar nahi khula -- sirf `monitoring-net` par. Data server se bahar nahi jata.
- **Agent:** LangChain `create_agent` (LangGraph) -- 3 **read-only** tools:
  `list_open_problems`, `check_host`, `hosts_overview`. Ye portal ke existing
  `services/zabbix.py` use karte hain (wahi cache). Assistant Zabbix mein
  kuch bhi badal nahi sakta.
- **Tenant isolation:** tools har request par user ke tenant hostgroup se
  bante hain (baaki pages wala hi rule). Model ko hostgroup choose karne ka
  option hi nahi diya -- dusre customer ka data nahi maang sakta.
- **Streaming:** `POST /api/assistant/chat` NDJSON stream karta hai
  (`X-Accel-Buffering: no` header se nginx buffer nahi karta; har 10s ping
  taaki nginx ka 60s timeout na lage). nginx.conf mein koi change nahi.
- **Ek baar mein ek jawab:** CPU par ek hi generation chalti hai; doosra user
  20s tak wait karta hai, phir "busy" message (`LLM_QUEUE_WAIT_SECONDS`).
- **Speed (2026-10-11, crypto-miners chalte hue):** tool call ~5s, pehla
  token ~20s, poora jawab 30-80s. System prompt mein jaan-bujh kar sirf
  date hai (time nahi) -- prompt prefix same rehta hai to Ollama KV cache
  reuse karta hai; per-minute time daalne par pehla token 65s tha.
- `.env` (optional): `LLM_ENABLED=false` (feature band, 503), `LLM_MODEL`
  (doosra model -- pehle `docker exec ollama ollama pull <model>`).
- Model pull `deploy.sh` step 3b mein hai; manually:
  `docker exec ollama ollama pull qwen2.5:3b-instruct-q4_K_M`
- Rollback: `customer-portal.bak-2026-10-11/` + `docker-compose.yml.bak-2026-10-11`.

## 16. Ollama ke aur kaam (2026-10-11)
Sab ek hi local model (`LLM_MODEL`, num_ctx 4096) use karte hain -- Ollama ek
time par ek hi jawab banata hai, baaki queue mein wait karte hain. Sab
read-only / suggestion hain, sirf #f category set karta hai.

a) **Assistant ke 4 naye tools** (`routers/assistant.py`): `host_metrics`
   (CPU/memory/har drive ka disk -- avg/peak/now, 1h..30d, VictoriaMetrics se),
   `tickets_overview` (GLPI open/pending/resolved/overdue + naye open tickets),
   `sla_summary` (SLA page wahi calculation, kisi bhi mahine ka),
   `internet_links` (WAN links + internet reachability, Dashboard card jaisa).
   Tenant isolation same: host label sirf tenant ke hosts ka, GLPI tenant ki entity.
b) **RCA -> GLPI**: `rca-service` Zabbix mein likhne ke baad wahi RCA event ke
   GLPI ticket par **private follow-up** daalta hai (`glpi-webhook` ka naya
   `POST /rca`). Ticket abhi na bana ho to 2 min baad ek retry. Duplicate-suppressed
   event ka apna ticket nahi hota -> skip. Band: rca-service env `GLPI_RCA_URL=`.
c) **Teams report mein AI summary**: `send_team_report.py` card mein 3-4 line
   ka paragraph (wahi jo PDF mein -- #e).
d) **Weekly noise salah**: `analyze_alert_noise.py --advise` -- top
   `ANALYZE_ADVISE_N` (10) noisy alerts par trigger expression dekh kar 1-line
   fix suggestion, Teams par post. Kuch apply nahi karta. Cron: Monday 9:00
   (`/var/log/zabbix-noise-advice.log`). Fix: 30-din ka ek `event.get` zabbix-web
   ki PHP memory (128M) khatam kar deta tha -> ab 1-1 din ke chunks; aur Zabbix
   7.x mein hata `select_acknowledges` param nikala (script pehle chalti hi nahi thi).
e) **PDF Executive summary**: `services/llm.py` `report_summary()` -- report ke
   apne numbers se 3-4 line ka paragraph, PDF ke Executive Summary box mein.
   Pehli download ~20s extra, phir 30 min cache. LLM busy/off ho to report bina
   paragraph ke (pehle jaisi). `.env`: `LLM_REPORT_SUMMARY=false` band,
   `LLM_REPORT_TIMEOUT_SECONDS` (120).
f) **GLPI ticket triage** (`zabbix-glpi-integration/ticket_classifier.py`):
   insaan wale (non-`[Zabbix]`) naye open tickets jinki category khaali hai --
   category set karta hai (12 categories, pehli baar GLPI mein ban jaati hain,
   `TRIAGE_CATEGORIES`), urgency sirf private follow-up mein suggest (badalta nahi).
   Cron har 10 min (`/var/log/glpi-ticket-triage.log`). Band: `TRIAGE_ENABLED=false`.
- Rollback: `*.bak-2026-10-11-ai` (customer-portal, zabbix-glpi-integration,
  rca-service, scripts, docker-compose.yml) + `/root/crontab.bak-2026-10-11`.

## Important - please read before running on your server
Main is server (10.20.31.32) tak network se pahunch nahi sakta (sandboxed
environment), isliye maine sab scripts syntax-check kiye hain (bash -n,
python compile, yaml parse) lekin live Zabbix instance ke against test nahi
kar paaya. Pehli baar chalane se pehle:
1. `.env` check kar lo (ZABBIX_PASSWORD sahi ho)
2. `./deploy.sh` chalao ek non-critical/test window mein pehli baar
3. Zabbix UI > Data collection > Event correlation mein rule dikh jayegi
4. Zabbix UI > Administration > Housekeeping mein retention values confirm kar lena
