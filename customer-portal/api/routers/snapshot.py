"""Public, no-login "Infrastructure Status Snapshot" page -- the thing the
Teams full-status card's "View full snapshot" button links to.

Renders live data (same sources send_full_status_teams.py uses: Zabbix hosts,
VictoriaMetrics website checks, Zabbix WAN links, CCTV/NVR status) as one self-contained HTML
page on every request, so the link always shows current status instead of a
frozen point-in-time snapshot. No auth dependency -- same reasoning as
routers/reports.py's signed /download link: whoever opens this is reading the
Teams channel, not necessarily someone with a portal login, and unlike the
report PDF this has no per-tenant/customer data to protect (it's the internal
NOC-facing host/site/WAN overview), so no signature is needed either.
"""
from datetime import datetime

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from services.zabbix import zabbix, categorize_device_type, host_status, get_nvr_status
from services.vm import vm

router = APIRouter(prefix="/api/snapshot", tags=["snapshot"])

CIRC = 2 * 3.14159265358979 * 66  # r=66 donut circumference, matches the SVG below
HDD_OK = ("ok", "idle", "sleep")  # same healthy states as the HDD trigger in scripts/setup_nvr_isapi.py


def _esc(s) -> str:
    return (str(s)
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _cert_badge(days_left) -> str:
    if days_left is None:
        return '<span class="cert-badge cert-none">no cert check</span>'
    if days_left < 45:
        return f'<span class="cert-badge cert-warn">cert &middot; {days_left:.0f}d</span>'
    return f'<span class="cert-badge cert-ok">cert &middot; {days_left:.0f}d</span>'


def _site_status_pill(status: str) -> str:
    if status == "up":
        return '<span class="pill-up">UP</span>'
    if status == "down":
        return '<span class="pill-down">DOWN</span>'
    return '<span class="pill-muted">UNKNOWN</span>'


def _wan_status_pill(status: str) -> str:
    if status == "up":
        return '<span class="pill-up">UP</span>'
    if status == "no_traffic":
        return '<span class="pill-warn">NO TRAFFIC</span>'
    if status == "down":
        return '<span class="pill-down">DOWN</span>'
    return '<span class="pill-muted">UNKNOWN</span>'


async def build_snapshot_html() -> str:
    try:
        hosts = await zabbix.get_hosts("")
    except Exception:
        hosts = []
    try:
        sites = await vm.get_websites()
    except Exception:
        sites = []
    try:
        wan_links = await zabbix.get_wan_links()
    except Exception:
        wan_links = []
    try:
        nvrs = await get_nvr_status("")
    except Exception:
        nvrs = []

    up = down = unknown = maint = 0
    down_hosts = []
    by_type: dict[str, dict[str, int]] = {}
    for h in hosts:
        name = h.get("name") or h.get("host", "Unknown")
        groups = [g["name"] for g in h.get("hostgroups", [])]
        dtype = categorize_device_type(groups)
        status = host_status(h)
        in_maint = h.get("maintenance_status") == "1"
        ip = next((i["ip"] for i in h.get("interfaces", []) if i.get("ip")), None)

        t = by_type.setdefault(dtype, {"up": 0, "down": 0, "unknown": 0, "maint": 0, "total": 0})
        t["total"] += 1
        if in_maint:
            maint += 1
            t["maint"] += 1
        elif status == "up":
            up += 1
            t["up"] += 1
        elif status == "down":
            down += 1
            t["down"] += 1
            down_hosts.append((name, ip, dtype))
        else:
            unknown += 1
            t["unknown"] += 1
    total = len(hosts)

    sites_up = sum(1 for s in sites if s.get("status") == "up")
    sites_down = [s for s in sites if s.get("status") != "up"]

    wan_ok = sum(1 for w in wan_links if w.get("status") == "up")
    wan_no_traffic = sum(1 for w in wan_links if w.get("status") == "no_traffic")
    wan_down = sum(1 for w in wan_links if w.get("status") == "down")
    wan_unknown = sum(1 for w in wan_links if w.get("status") == "unknown")
    wan_issues = [w for w in wan_links if w.get("status") != "up"]

    issue_count = len(down_hosts) + len(sites_down) + len(wan_issues)
    hard_down = bool(down_hosts) or wan_down > 0 or any(s.get("status") == "down" for s in sites_down)
    if issue_count == 0:
        chip_class, chip_text = "ok", "All systems normal"
    elif hard_down:
        chip_class, chip_text = "danger", f"{issue_count} item{'s' if issue_count != 1 else ''} need attention"
    else:
        chip_class, chip_text = "warning", f"{issue_count} item{'s' if issue_count != 1 else ''} need attention"

    reachable_pct = round(up / total * 100, 1) if total else 0.0
    up_arc = round(up / total * CIRC, 2) if total else 0
    down_arc = round(down / total * CIRC, 2) if total else 0

    donut_svg = f"""
        <svg viewBox="0 0 168 168" width="168" height="168">
          <circle cx="84" cy="84" r="66" fill="none" stroke="var(--surface-2)" stroke-width="20"></circle>
          <circle cx="84" cy="84" r="66" fill="none" stroke="var(--ok)" stroke-width="20"
                  stroke-dasharray="{up_arc} {CIRC:.2f}" stroke-dashoffset="0"
                  transform="rotate(-90 84 84)" stroke-linecap="butt"></circle>
          <circle cx="84" cy="84" r="66" fill="none" stroke="var(--danger)" stroke-width="20"
                  stroke-dasharray="{down_arc} {CIRC:.2f}" stroke-dashoffset="-{up_arc}"
                  transform="rotate(-90 84 84)" stroke-linecap="butt"></circle>
        </svg>"""

    type_rows = ""
    for dtype, c in sorted(by_type.items(), key=lambda kv: -kv[1]["total"]):
        t = c["total"]
        up_w = round(c["up"] / t * 100, 2) if t else 0
        down_w = round(c["down"] / t * 100, 2) if t else 0
        type_rows += f"""
      <div class="dtype-row">
        <div class="name">{_esc(dtype)}</div>
        <div class="bar"><div class="seg-up" style="width:{up_w}%"></div><div class="seg-down" style="width:{down_w}%"></div></div>
        <div class="count tab-nums">{c['up']} / {t}</div>
      </div>"""

    attention_html = ""
    if down_hosts:
        items = "".join(f"""
      <div class="down-item">
        <div class="who">
          <span class="host">{_esc(n)}</span>
          <span class="ip">{_esc(ip or 'no IP')}</span>
        </div>
        <div class="tags">
          <span class="type-pill">{_esc(dtype)}</span>
          <span class="status-pill">DOWN</span>
        </div>
      </div>""" for n, ip, dtype in down_hosts)
        attention_html = f"""
  <div class="attention">
    <p class="cap">
      <svg width="14" height="14" viewBox="0 0 16 16" fill="none"><path d="M8 1.5 15 14H1L8 1.5Z" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><path d="M8 6.3v3.6" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/><circle cx="8" cy="11.7" r="0.9" fill="currentColor"/></svg>
      Needs attention -- hosts down
    </p>
    <div class="down-list">{items}
    </div>
  </div>"""

    site_cards = "".join(f"""
      <div class="site-card">
        <div class="top"><span class="name">{_esc(s['name'])}</span>{_site_status_pill(s['status'])}</div>
        <div class="meta"><span class="mono">{f"{s['response_ms']} ms" if s.get('response_ms') is not None else '&mdash;'}</span>{_cert_badge(s.get('cert_days_left'))}</div>
      </div>""" for s in sites)
    site_panel = ""
    if sites:
        panel_class = "panel" if not sites_down else "panel warn"
        site_panel = f"""
  <div class="{panel_class}">
    <p class="cap">Website &amp; application monitoring &middot; {sites_up} / {len(sites)} up</p>
    <div class="site-grid">{site_cards}
    </div>
  </div>"""

    wan_cards = ""
    for w in wan_links:
        metrics = []
        if w.get("latency_ms") is not None:
            metrics.append(f"latency <b>{w['latency_ms']} ms</b>")
        if w.get("packet_loss_pct") is not None:
            metrics.append(f"loss <b>{w['packet_loss_pct']}%</b>")
        if w.get("bandwidth_in_mbps") is not None and w.get("bandwidth_out_mbps") is not None:
            metrics.append(f"in/out <b>{w['bandwidth_in_mbps']} / {w['bandwidth_out_mbps']} Mbps</b>")
        metrics_html = "".join(f"<span>{m}</span>" for m in metrics) or "<span>No port-level data</span>"
        card_class = "wan-card" if w.get("status") in ("up",) else "wan-card is-warn"
        wan_cards += f"""
      <div class="{card_class}">
        <div class="who"><span class="link-name">{_esc(w.get('link_name'))}</span><span class="site-label">{_esc(w.get('site'))}</span></div>
        <div class="metrics">{metrics_html}</div>
        {_wan_status_pill(w.get('status'))}
      </div>"""
    wan_panel = ""
    if wan_links:
        panel_class = "panel" if not wan_issues else "panel warn"
        summary_bits = [f"{wan_ok} up"]
        if wan_no_traffic:
            summary_bits.append(f"{wan_no_traffic} no traffic")
        if wan_down:
            summary_bits.append(f"{wan_down} down")
        if wan_unknown:
            summary_bits.append(f"{wan_unknown} unmonitored")
        wan_panel = f"""
  <div class="{panel_class}">
    <p class="cap">ISP / WAN links &middot; {' &middot; '.join(summary_bits)}</p>
    <div class="wan-list">{wan_cards}
    </div>
  </div>"""

    # CCTV / NVR: a camera whose online value is None dropped out of the NVR's
    # channel list, so it counts as "no data" (needs attention), not as fine.
    nvr_rows = []
    nvr_healthy = []
    nvr_nodata = []
    for n in nvrs:
        if n["state"] != "ok":
            label = {"auth_failed": "login failed"}.get(n["state"]) or ("port closed" if n.get("ping") else "unreachable")
            nvr_nodata.append((n, label))
            continue
        cams_nodata = [c["name"] for c in n.get("cameras", []) if c.get("online") is None]
        cams_off = [c["name"] for c in n.get("cameras", []) if c.get("online") is False]
        bad_hdd = [x for x in n["hdd"] if x not in HDD_OK]
        if (n["channels_online"] < n["channels_total"] or n["recording_active"] < n["recording_total"]
                or bad_hdd or not n["hdd"] or cams_nodata):
            nvr_rows.append((n, cams_off, cams_nodata, bad_hdd))
        else:
            nvr_healthy.append(n)

    nvr_cards = ""
    for n, cams_off, cams_nodata, bad_hdd in nvr_rows:
        metrics = [
            f"online <b>{n['channels_online']} / {n['channels_total']}</b>",
            f"recording <b>{n['recording_active']} / {n['recording_total']}</b>",
            f"HDD <b>{_esc(', '.join(n['hdd']) or 'none')}</b>",
        ]
        notes = []
        if cams_off:
            notes.append("offline: " + ", ".join(cams_off))
        if cams_nodata:
            notes.append("no data: " + ", ".join(cams_nodata))
        notes_html = f'<div class="nvr-notes">{_esc(" · ".join(notes))}</div>' if notes else ""
        nvr_cards += f"""
      <div class="wan-card is-warn">
        <div class="who"><span class="link-name">{_esc(n['name'])}</span>{notes_html}</div>
        <div class="metrics">{"".join(f"<span>{m}</span>" for m in metrics)}</div>
        <span class="pill-warn">ATTENTION</span>
      </div>"""
    for n, label in nvr_nodata:
        nvr_cards += f"""
      <div class="wan-card is-warn">
        <div class="who"><span class="link-name">{_esc(n['name'])}</span></div>
        <div class="metrics"><span>{_esc(label)}</span></div>
        <span class="pill-down">NO DATA</span>
      </div>"""
    nvr_ok_cards = "".join(f"""
      <div class="site-card">
        <div class="top"><span class="name">{_esc(n['name'])}</span><span class="pill-up">OK</span></div>
        <div class="meta"><span class="mono">{n['channels_online']}/{n['channels_total']} cams &middot; rec {n['recording_active']}/{n['recording_total']}</span></div>
      </div>""" for n in nvr_healthy)
    nvr_panel = ""
    if nvrs:
        panel_class = "panel" if not (nvr_rows or nvr_nodata) else "panel warn"
        summary_bits = [f"{len(nvr_healthy)} / {len(nvrs)} healthy"]
        if nvr_rows:
            summary_bits.append(f"{len(nvr_rows)} need attention")
        if nvr_nodata:
            summary_bits.append(f"{len(nvr_nodata)} no data")
        healthy_html = f"""
    <div class="site-grid nvr-ok">{nvr_ok_cards}
    </div>""" if nvr_healthy else ""
        nvr_panel = f"""
  <div class="{panel_class}">
    <p class="cap">CCTV / NVR &middot; {' &middot; '.join(summary_bits)}</p>
    <div class="wan-list">{nvr_cards}
    </div>{healthy_html}
  </div>"""

    ts = datetime.now().strftime("%a, %d %b %Y &ndash; %H:%M IST")

    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Infrastructure Status Snapshot</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600;700&display=swap">
<style>{_STYLE}</style>
</head>
<body>
<div class="sheet">
  <div class="header">
    <div>
      <p class="eyebrow">Customer Reporting Portal &middot; Dashboard</p>
      <h1>Infrastructure Host Status</h1>
      <p class="sub">Live pull from Zabbix &middot; <span class="mono">{ts}</span></p>
    </div>
    <div class="health-chip chip-{chip_class}"><span class="dot"></span>{chip_text}</div>
  </div>

  <div class="stats">
    <div class="stat"><div class="n tab-nums">{total}</div><div class="l">Total hosts</div></div>
    <div class="stat up"><div class="n tab-nums">{up}</div><div class="l">Up</div></div>
    <div class="stat down"><div class="n tab-nums">{down}</div><div class="l">Down</div></div>
    <div class="stat"><div class="n tab-nums">{unknown}</div><div class="l">Unknown</div></div>
    <div class="stat"><div class="n tab-nums">{maint}</div><div class="l">Maintenance</div></div>
  </div>

  <div class="body-grid">
    <div class="donut-block">
      <p class="cap">Overall</p>
      <div class="donut-wrap">{donut_svg}
        <div class="donut-center">
          <div class="pct tab-nums">{reachable_pct}%</div>
          <div class="pct-l">reachable</div>
        </div>
      </div>
      <div class="legend">
        <span><i style="background:var(--ok)"></i>Up</span>
        <span><i style="background:var(--danger)"></i>Down</span>
      </div>
    </div>

    <div class="breakdown">
      <p class="cap">By device type</p>{type_rows}
    </div>
  </div>
{attention_html}{site_panel}{wan_panel}{nvr_panel}
  <div class="footer">
    <p class="src">Source: <b>Zabbix</b> + <b>VictoriaMetrics</b> via Customer Reporting Portal API &middot; hosts, websites, ISP/WAN links &amp; CCTV/NVR</p>
  </div>
</div>
</body>
</html>"""


_STYLE = """
  :root {
    --bg: #F5F7FA;
    --surface: #FFFFFF;
    --surface-2: #F0F3F7;
    --border: #DCE3EC;
    --text: #101828;
    --text-muted: #5B6472;
    --text-faint: #8A93A3;
    --accent: #2358D6;
    --accent-soft: #E8EEFC;
    --ok: #0E9F52;
    --ok-soft: #E5F7ED;
    --danger: #D9342B;
    --danger-soft: #FCE9E7;
    --warning: #B4740E;
    --warning-soft: #FBF0DD;
  }

  @media (prefers-color-scheme: dark) {
    :root:not([data-theme="light"]) {
      --bg: #0A0F1A;
      --surface: #10182A;
      --surface-2: #16213A;
      --border: #253352;
      --text: #E7ECF6;
      --text-muted: #99A5BE;
      --text-faint: #6C7893;
      --accent: #6C94F2;
      --accent-soft: #182342;
      --ok: #3FD183;
      --ok-soft: #10281C;
      --danger: #F26E64;
      --danger-soft: #351717;
      --warning: #E3AC3F;
      --warning-soft: #332510;
    }
  }

  :root[data-theme="dark"] {
    --bg: #0A0F1A;
    --surface: #10182A;
    --surface-2: #16213A;
    --border: #253352;
    --text: #E7ECF6;
    --text-muted: #99A5BE;
    --text-faint: #6C7893;
    --accent: #6C94F2;
    --accent-soft: #182342;
    --ok: #3FD183;
    --ok-soft: #10281C;
    --danger: #F26E64;
    --danger-soft: #351717;
    --warning: #E3AC3F;
    --warning-soft: #332510;
  }

  * { box-sizing: border-box; }

  body {
    background: var(--bg);
    color: var(--text);
    font-family: "IBM Plex Sans", system-ui, sans-serif;
    padding: 28px 20px 40px;
    margin: 0;
    display: flex;
    justify-content: center;
  }

  .mono { font-family: "IBM Plex Mono", ui-monospace, monospace; }
  .tab-nums { font-variant-numeric: tabular-nums; }

  .sheet {
    width: 100%;
    max-width: 880px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    overflow: hidden;
  }

  .header {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 16px;
    padding: 22px 26px 20px;
    border-bottom: 1px solid var(--border);
    flex-wrap: wrap;
  }
  .header .eyebrow {
    font-size: 11.5px;
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--accent);
    margin: 0 0 6px;
  }
  .header h1 {
    margin: 0;
    font-size: 22px;
    font-weight: 700;
    letter-spacing: -0.01em;
    text-wrap: balance;
  }
  .header .sub {
    margin: 6px 0 0;
    font-size: 13px;
    color: var(--text-muted);
  }
  .header .sub .mono { color: var(--text-faint); }

  .health-chip {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 8px 14px;
    border-radius: 999px;
    font-size: 13px;
    font-weight: 600;
    white-space: nowrap;
  }
  .health-chip.chip-ok { background: var(--ok-soft); color: var(--ok); }
  .health-chip.chip-warning { background: var(--warning-soft); color: var(--warning); }
  .health-chip.chip-danger { background: var(--danger-soft); color: var(--danger); }
  .health-chip .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: currentColor;
  }

  .stats {
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    gap: 1px;
    background: var(--border);
  }
  .stat {
    background: var(--surface);
    padding: 16px 14px 15px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .stat .n {
    font-family: "IBM Plex Mono", monospace;
    font-size: 26px;
    font-weight: 600;
    line-height: 1;
  }
  .stat .l {
    font-size: 11.5px;
    color: var(--text-muted);
    font-weight: 500;
  }
  .stat.up .n { color: var(--ok); }
  .stat.down .n { color: var(--danger); }

  .body-grid {
    display: grid;
    grid-template-columns: 200px 1fr;
    gap: 24px;
    padding: 22px 26px 6px;
  }

  .donut-block { display: flex; flex-direction: column; align-items: center; gap: 10px; }
  .donut-block .cap {
    font-size: 11.5px;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--text-faint);
    align-self: flex-start;
  }
  .donut-wrap { position: relative; width: 168px; height: 168px; }
  .donut-center {
    position: absolute;
    inset: 0;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
  }
  .donut-center .pct {
    font-family: "IBM Plex Mono", monospace;
    font-size: 24px;
    font-weight: 700;
  }
  .donut-center .pct-l {
    font-size: 10.5px;
    color: var(--text-muted);
    margin-top: 1px;
  }
  .legend { display: flex; gap: 16px; font-size: 12px; color: var(--text-muted); }
  .legend span { display: inline-flex; align-items: center; gap: 5px; }
  .legend i { width: 8px; height: 8px; border-radius: 2px; display: inline-block; }

  .breakdown .cap {
    font-size: 11.5px;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--text-faint);
    margin: 0 0 12px;
  }
  .dtype-row {
    display: grid;
    grid-template-columns: 100px 1fr 64px;
    align-items: center;
    gap: 10px;
    padding: 7px 0;
  }
  .dtype-row .name { font-size: 13px; font-weight: 500; }
  .dtype-row .count {
    font-family: "IBM Plex Mono", monospace;
    font-size: 12px;
    color: var(--text-muted);
    text-align: right;
  }
  .bar {
    height: 8px;
    border-radius: 4px;
    background: var(--surface-2);
    overflow: hidden;
    display: flex;
  }
  .bar .seg-up { background: var(--ok); height: 100%; }
  .bar .seg-down { background: var(--danger); height: 100%; }

  .attention {
    margin: 22px 26px 4px;
    border: 1px solid var(--danger);
    background: var(--danger-soft);
    border-radius: 10px;
    padding: 14px 16px 16px;
  }
  .attention .cap {
    display: flex;
    align-items: center;
    gap: 7px;
    font-size: 12.5px;
    font-weight: 700;
    color: var(--danger);
    letter-spacing: 0.02em;
    margin: 0 0 12px;
  }
  .attention .cap svg { flex: none; }
  .down-list { display: flex; flex-direction: column; gap: 8px; }
  .down-item {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
    flex-wrap: wrap;
  }
  .down-item .who { display: flex; flex-direction: column; gap: 2px; }
  .down-item .host { font-size: 13.5px; font-weight: 600; }
  .down-item .ip { font-family: "IBM Plex Mono", monospace; font-size: 12px; color: var(--text-muted); }
  .down-item .tags { display: flex; align-items: center; gap: 8px; }
  .type-pill {
    font-size: 11px;
    font-weight: 500;
    color: var(--text-muted);
    background: var(--surface-2);
    border: 1px solid var(--border);
    padding: 3px 9px;
    border-radius: 999px;
  }
  .status-pill {
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.03em;
    color: var(--danger);
    background: var(--danger-soft);
    border: 1px solid var(--danger);
    padding: 3px 9px;
    border-radius: 999px;
  }

  .panel {
    margin: 22px 26px 4px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    border-radius: 10px;
    padding: 14px 16px 16px;
  }
  .panel.warn { border-color: var(--warning); background: var(--warning-soft); }
  .panel .cap {
    font-size: 12.5px;
    font-weight: 700;
    color: var(--text-muted);
    letter-spacing: 0.02em;
    margin: 0 0 12px;
  }
  .panel.warn .cap { color: var(--warning); }

  .site-grid {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 8px;
  }
  .site-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .site-card .top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .site-card .name { font-size: 12.5px; font-weight: 600; overflow-wrap: anywhere; }
  .pill-up {
    font-size: 10.5px; font-weight: 700; letter-spacing: 0.03em;
    color: var(--ok); background: var(--ok-soft); border: 1px solid var(--ok);
    padding: 2px 8px; border-radius: 999px; white-space: nowrap;
  }
  .pill-down {
    font-size: 10.5px; font-weight: 700; letter-spacing: 0.03em;
    color: var(--danger); background: var(--danger-soft); border: 1px solid var(--danger);
    padding: 2px 8px; border-radius: 999px; white-space: nowrap;
  }
  .site-card .meta { display: flex; align-items: center; justify-content: space-between; font-size: 11px; color: var(--text-muted); }
  .site-card .meta .mono { font-size: 11px; }
  .cert-badge { font-size: 10.5px; font-weight: 600; padding: 2px 7px; border-radius: 5px; }
  .cert-ok { color: var(--ok); background: var(--ok-soft); }
  .cert-warn { color: var(--warning); background: var(--warning-soft); }
  .cert-none { color: var(--text-faint); background: var(--surface-2); }

  .wan-list { display: flex; flex-direction: column; gap: 8px; }
  .wan-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
  }
  .wan-card.is-warn { border-color: var(--warning); }
  .wan-card .who { display: flex; flex-direction: column; gap: 2px; min-width: 180px; }
  .wan-card .link-name { font-size: 13px; font-weight: 600; }
  .wan-card .site-label { font-size: 11px; color: var(--text-faint); text-transform: uppercase; letter-spacing: 0.04em; }
  .wan-card .metrics { display: flex; gap: 16px; font-size: 11.5px; color: var(--text-muted); }
  .wan-card .metrics b { color: var(--text); font-weight: 600; font-family: "IBM Plex Mono", monospace; }
  .pill-warn {
    font-size: 10.5px; font-weight: 700; letter-spacing: 0.03em;
    color: var(--warning); background: var(--warning-soft); border: 1px solid var(--warning);
    padding: 2px 8px; border-radius: 999px; white-space: nowrap;
  }
  .nvr-notes { font-size: 11px; color: var(--text-muted); max-width: 420px; }
  .site-grid.nvr-ok { margin-top: 10px; }
  .pill-muted {
    font-size: 10.5px; font-weight: 700; letter-spacing: 0.03em;
    color: var(--text-faint); background: var(--surface-2); border: 1px solid var(--border);
    padding: 2px 8px; border-radius: 999px; white-space: nowrap;
  }

  .footer {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 16px 26px 20px;
    margin-top: 10px;
    flex-wrap: wrap;
  }
  .footer .src {
    font-size: 11.5px;
    color: var(--text-faint);
  }
  .footer .src b { color: var(--text-muted); font-weight: 600; }

  @media (max-width: 620px) {
    .stats { grid-template-columns: repeat(3, 1fr); }
    .stats .stat:nth-child(4), .stats .stat:nth-child(5) { border-top: 1px solid var(--border); }
    .body-grid { grid-template-columns: 1fr; }
    .donut-block { flex-direction: row; align-items: center; justify-content: flex-start; }
    .donut-block .cap { display: none; }
    .site-grid { grid-template-columns: repeat(2, 1fr); }
    .wan-card .metrics { gap: 10px; flex-wrap: wrap; }
  }
"""


@router.get("", response_class=HTMLResponse)
async def get_snapshot():
    return await build_snapshot_html()
