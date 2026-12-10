"""
Emails the same host / website / ISP-WAN / CCTV-NVR status that
send_full_status_teams.py posts to Teams, as an HTML mail with the same report attached as a PDF, via the portal's
SMTP settings (SMTP_HOST/PORT/USER/PASSWORD, SMTP_FROM).

Recipients come from STATUS_REPORT_EMAILS (comma separated) or --to.

  docker exec customer-portal-api python /app/send_full_status_email.py --dry-run [--pdf-out /tmp/x.pdf]
  docker exec customer-portal-api python /app/send_full_status_email.py --to a@x.com,b@y.com
"""
import argparse
import asyncio
import html
import os
import smtplib
import ssl
import sys
from datetime import datetime
from email.message import EmailMessage
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from services.zabbix import zabbix, categorize_device_type, host_status, get_nvr_status
from routers.snapshot import HDD_OK
from services.vm import vm

SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip() or SMTP_USER
# Name to verify the server certificate against, when it differs from
# SMTP_HOST (webmail.mysecuremail.email presents the mbox2.mysecuremail.email cert).
SMTP_TLS_NAME = os.environ.get("SMTP_TLS_NAME", "").strip() or SMTP_HOST
SERVER_IP = os.environ.get("SERVER_IP", "localhost")
SNAPSHOT_URL = f"https://{SERVER_IP}/api/snapshot"
COMPANY = os.environ.get("PORTAL_COMPANY_NAME", "Customer Reporting Portal")


async def collect():
    """Same data and rules as send_full_status_teams.py."""
    hosts = await zabbix.get_hosts("")
    up = down = unknown = maint = 0
    down_hosts = []
    for h in hosts:
        name = h.get("name") or h.get("host", "Unknown")
        groups = [g["name"] for g in h.get("hostgroups", [])]
        dtype = categorize_device_type(groups)
        status = host_status(h)
        ip = next((i["ip"] for i in h.get("interfaces", []) if i.get("ip")), None)
        if h.get("maintenance_status") == "1":
            maint += 1
        elif status == "up":
            up += 1
        elif status == "down":
            down += 1
            down_hosts.append((name, ip, dtype))
        else:
            unknown += 1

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

    nvr_ok = [n for n in nvrs if n["state"] == "ok"]
    nvr_attention = [n for n in nvr_ok if n["channels_online"] < n["channels_total"]
                     or n["recording_active"] < n["recording_total"]
                     or not n["hdd"] or any(x not in HDD_OK for x in n["hdd"])
                     or any(c.get("online") is None for c in n.get("cameras", []))]
    nvr_rows = await nvr_table(nvrs)
    return dict(
        nvr_rows=nvr_rows,
        total=len(hosts), up=up, down=down, unknown=unknown, maint=maint, down_hosts=down_hosts,
        sites=sites, sites_down=[s for s in sites if s.get("status") != "up"],
        wan=wan_links, wan_issues=[w for w in wan_links if w.get("status") != "up"],
        nvrs=nvrs, nvr_ok=nvr_ok, nvr_attention=nvr_attention,
        nvr_nodata=[n for n in nvrs if n["state"] != "ok"],
    )


async def nvr_table(nvrs):
    """One row per NVR for the mail/PDF: status, cameras, recording, HDD and the
    names of the cameras behind any problem. Channels whose items have no
    current value (camera removed from the NVR, item unsupported) are listed as
    "no status" instead of being silently counted against the NVR."""
    last_seen = {}
    offline = [n["name"] for n in nvrs if n["state"] != "ok"]
    if offline:
        try:
            hs = await zabbix._call("host.get", {"output": ["hostid", "name"], "filter": {"name": offline}})
            its = await zabbix._call("item.get", {"output": ["hostid", "lastclock"], "hostids": [h["hostid"] for h in hs],
                                                  "search": {"key_": "nvr."}, "startSearch": True})
            name_of = {h["hostid"]: h["name"] for h in hs}
            for i in its:
                c = int(i.get("lastclock") or 0)
                if c:
                    n = name_of[i["hostid"]]
                    last_seen[n] = max(last_seen.get(n, 0), c)
        except Exception:
            pass

    def ago(ts):
        if not ts:
            return "over 24 h ago"  # item.get only reports values from the last 24 h
        m = int((datetime.now().timestamp() - ts) / 60)
        return f"{m} min ago" if m < 60 else f"{m // 60} h ago" if m < 2880 else f"{m // 1440} days ago"

    rows = []
    for n in nvrs:
        cams = n.get("cameras", [])
        if n["state"] != "ok":
            why = "login failed" if n["state"] == "auth_failed" else "not reachable"
            rows.append(dict(name=n["name"], status="Offline", cams="-", rec="-", hdd="-",
                             detail=f"{why}, last data {ago(last_seen.get(n['name']))}"))
            continue
        off = [c["name"] for c in cams if c["online"] is False]
        norec = [c["name"] for c in cams if c["online"] is not False and c["recording"] is False]
        nostat = [c["name"] for c in cams if c["online"] is None]
        bad_hdd = [x for x in n["hdd"] if x not in HDD_OK]
        detail = []
        if off:
            detail.append("Offline: " + ", ".join(off))
        if norec:
            detail.append("Not recording: " + ", ".join(norec))
        if not n["hdd"]:
            detail.append("No HDD status")
        elif bad_hdd:
            detail.append("HDD " + ", ".join(bad_hdd))
        if nostat:
            detail.append("No status (removed/unsupported): " + ", ".join(nostat))
        reporting = [c for c in cams if c["online"] is not None]
        rows.append(dict(
            name=n["name"],
            status="Attention" if detail else "OK",
            cams=f'{sum(1 for c in reporting if c["online"])}/{len(reporting)}',
            rec=f'{sum(1 for c in cams if c["recording"])}/{sum(1 for c in cams if c["recording"] is not None)}',
            hdd=", ".join(n["hdd"]) or "-",
            detail="; ".join(detail) or "-"))
    order = {"Offline": 0, "Attention": 1, "OK": 2}
    rows.sort(key=lambda r: (order[r["status"]], r["name"].lower()))
    return rows


def nvr_summary(rows):
    c = {k: sum(1 for r in rows if r["status"] == k) for k in ("OK", "Attention", "Offline")}
    return c, f'{c["OK"]}/{len(rows)} OK, {c["Attention"]} need attention, {c["Offline"]} offline'


def e(x):
    return html.escape(str(x if x is not None else "-"))


def section(title, ok, summary, rows=None, headers=None):
    color = "#1a7f37" if ok else "#cf222e"
    out = (f'<h3 style="margin:18px 0 6px;font-size:15px">'
           f'<span style="color:{color}">&#9679;</span> {e(title)} '
           f'<span style="font-weight:normal;color:#555">&mdash; {e(summary)}</span></h3>')
    if rows:
        th = "".join(f'<th style="text-align:left;padding:4px 8px;border-bottom:1px solid #ccc">{e(h)}</th>' for h in headers)
        tr = "".join("<tr>" + "".join(f'<td style="padding:4px 8px;border-bottom:1px solid #eee">{e(c)}</td>' for c in r) + "</tr>" for r in rows)
        out += f'<table style="border-collapse:collapse;font-size:13px"><tr>{th}</tr>{tr}</table>'
    return out


# Same palette as services/pdf_gen.py
PRIMARY = colors.HexColor("#3b82f6")
DARK_BG = colors.HexColor("#1e293b")
SUCCESS = colors.HexColor("#10b981")
DANGER = colors.HexColor("#ef4444")
LIGHT_GRAY = colors.HexColor("#f1f5f9")
MID_GRAY = colors.HexColor("#64748b")


def build_pdf(d, now):
    """A4 PDF with the same sections and rows as the HTML mail body."""
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.6 * cm, rightMargin=1.6 * cm,
                            topMargin=1.6 * cm, bottomMargin=1.6 * cm,
                            title=f"{COMPANY} - Full Status", author=COMPANY)
    title = ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=PRIMARY, spaceAfter=4)
    sub = ParagraphStyle("s", fontSize=9, textColor=MID_GRAY, spaceAfter=12)
    h = ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=12, textColor=DARK_BG, spaceBefore=12, spaceAfter=6)
    cell = ParagraphStyle("c", fontSize=8.5, leading=11, textColor=DARK_BG)
    head = ParagraphStyle("hc", parent=cell, fontName="Helvetica-Bold", textColor=colors.white)
    el = [Paragraph(escape(f"{COMPANY} - Full Status"), title), Paragraph(escape(now), sub)]

    def sect(name, ok, summary, rows, headers, widths):
        dot = "#10b981" if ok else "#ef4444"
        el.append(Paragraph(f'<font color="{dot}">&#9679;</font> {escape(name)} '
                            f'<font size="9" color="#64748b">- {escape(summary)}</font>', h))
        if rows:
            data = [[Paragraph(escape(x), head) for x in headers]]
            data += [[Paragraph(escape(str(c if c is not None else "-")), cell) for c in r] for r in rows]
            t = Table(data, colWidths=[w * cm for w in widths], repeatRows=1)
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), DARK_BG),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT_GRAY]),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]))
            el.append(t)

    # Summary tiles
    sites_up = len(d["sites"]) - len(d["sites_down"])
    wan_ok = len(d["wan"]) - len(d["wan_issues"])
    nvr_c, _ = nvr_summary(d["nvr_rows"])
    tiles = [("Hosts up", f'{d["up"]}/{d["total"]}', d["down"] == 0),
             ("Websites up", f'{sites_up}/{len(d["sites"])}', not d["sites_down"]),
             ("WAN links up", f'{wan_ok}/{len(d["wan"])}', not d["wan_issues"])]
    if d["nvr_rows"]:
        tiles.append(("NVR OK", f'{nvr_c["OK"]}/{len(d["nvr_rows"])}', nvr_c["OK"] == len(d["nvr_rows"])))
    big = ParagraphStyle("b", fontName="Helvetica-Bold", fontSize=16, leading=19, alignment=1)
    lab = ParagraphStyle("l", fontSize=8, textColor=MID_GRAY, alignment=1)
    row = [[Paragraph(f'<font color="{"#10b981" if ok else "#ef4444"}">{escape(v)}</font>', big),
            Paragraph(escape(k), lab)] for k, v, ok in tiles]
    tt = Table([row], colWidths=[(17.8 / len(tiles)) * cm] * len(tiles))
    tt.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")),
                            ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")),
                            ("BACKGROUND", (0, 0), (-1, -1), LIGHT_GRAY),
                            ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    el += [tt, Spacer(1, 4)]

    sect("Hosts", d["down"] == 0,
         f'{d["up"]}/{d["total"]} up, {d["down"]} down, {d["unknown"]} unknown, {d["maint"]} in maintenance',
         [(n, ip or "no IP", t) for n, ip, t in d["down_hosts"]], ["Down host", "IP", "Type"], [8.8, 4, 5])
    rows = [(x.get("name"), x.get("status")) for x in d["sites_down"]]
    hdr = ["Website", "Status"]
    if not rows:
        rows = [(x["name"], f'cert expires in {x["cert_days_left"]:.0f}d') for x in d["sites"]
                if x.get("cert_days_left") is not None and x["cert_days_left"] < 45]
        hdr = ["SSL renewing soon", "Expiry"]
    sect("Websites", not d["sites_down"], f'{sites_up}/{len(d["sites"])} up', rows, hdr, [11.8, 6])
    sect("ISP / WAN links", not d["wan_issues"], f'{wan_ok}/{len(d["wan"])} up',
         [(w.get("link_name"), w.get("site"), w.get("status"),
           f'{w["packet_loss_pct"]}%' if w.get("packet_loss_pct") is not None else "-") for w in d["wan_issues"]],
         ["Link", "Site", "Status", "Loss"], [6.3, 5, 4, 2.5])
    if d["nvr_rows"]:
        c, summ = nvr_summary(d["nvr_rows"])
        el.append(Paragraph(f'<font color="{"#10b981" if c["OK"] == len(d["nvr_rows"]) else "#ef4444"}">&#9679;</font> '
                            f'CCTV / NVR <font size="9" color="#64748b">- {escape(summ)}</font>', h))
        colour = {"OK": "#10b981", "Attention": "#d97706", "Offline": "#ef4444"}
        data = [[Paragraph(x, head) for x in ("NVR", "Status", "Cams", "Rec", "HDD", "Details")]]
        for r in d["nvr_rows"]:
            data.append([Paragraph(escape(r["name"]), cell),
                         Paragraph(f'<font color="{colour[r["status"]]}"><b>{r["status"]}</b></font>', cell),
                         Paragraph(r["cams"], cell), Paragraph(r["rec"], cell),
                         Paragraph(escape(r["hdd"]), cell), Paragraph(escape(r["detail"]), cell)])
        t = Table(data, colWidths=[w * cm for w in (4.4, 1.8, 1.3, 1.3, 1.6, 7.4)], repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), DARK_BG),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT_GRAY]),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        el.append(t)

    el += [Spacer(1, 14), Paragraph(f'Full snapshot: <link href="{escape(SNAPSHOT_URL)}" color="#3b82f6">'
                                    f'{escape(SNAPSHOT_URL)}</link>', sub)]
    doc.build(el)
    return buf.getvalue()


def build(d):
    now = datetime.now().strftime("%d %b %Y, %I:%M %p")
    parts = []
    parts.append(section("Hosts", d["down"] == 0,
        f'{d["up"]}/{d["total"]} up, {d["down"]} down, {d["unknown"]} unknown, {d["maint"]} in maintenance',
        [(n, ip or "no IP", t) for n, ip, t in d["down_hosts"]], ["Down host", "IP", "Type"]))

    sites_up = len(d["sites"]) - len(d["sites_down"])
    rows = [(s.get("name"), s.get("status")) for s in d["sites_down"]]
    hdr = ["Website", "Status"]
    if not rows:
        rows = [(s["name"], f'cert expires in {s["cert_days_left"]:.0f}d') for s in d["sites"]
                if s.get("cert_days_left") is not None and s["cert_days_left"] < 45]
        hdr = ["SSL renewing soon", "Expiry"]
    parts.append(section("Websites", not d["sites_down"], f'{sites_up}/{len(d["sites"])} up', rows, hdr))

    wan_ok = len(d["wan"]) - len(d["wan_issues"])
    parts.append(section("ISP / WAN links", not d["wan_issues"], f'{wan_ok}/{len(d["wan"])} up',
        [(w.get("link_name"), w.get("site"), w.get("status"),
          f'{w["packet_loss_pct"]}%' if w.get("packet_loss_pct") is not None else "-") for w in d["wan_issues"]],
        ["Link", "Site", "Status", "Loss"]))

    if d["nvr_rows"]:
        c, summ = nvr_summary(d["nvr_rows"])
        parts.append(section("CCTV / NVR", c["OK"] == len(d["nvr_rows"]), summ,
            [(r["name"], r["status"], r["cams"], r["rec"], r["hdd"], r["detail"]) for r in d["nvr_rows"]],
            ["NVR", "Status", "Cameras online", "Recording", "HDD", "Details"]))

    body = (f'<div style="font-family:Segoe UI,Arial,sans-serif;color:#222;max-width:760px">'
            f'<h2 style="margin:0 0 4px">{e(COMPANY)} &mdash; Full Status</h2>'
            f'<div style="color:#666;font-size:12px">{e(now)}</div>{"".join(parts)}'
            f'<p style="margin-top:20px"><a href="{e(SNAPSHOT_URL)}" style="background:#0969da;color:#fff;'
            f'padding:8px 14px;border-radius:4px;text-decoration:none">View full snapshot</a></p></div>')

    bad = d["down"] + len(d["sites_down"]) + len(d["wan_issues"]) + sum(1 for r in d["nvr_rows"] if r["status"] != "OK")
    subject = f'[{"ALERT" if bad else "OK"}] Full Status {now} -- hosts {d["up"]}/{d["total"]} up' + (f', {bad} issue(s)' if bad else "")

    text = [f"{COMPANY} -- Full Status ({now})",
            f'Hosts: {d["up"]}/{d["total"]} up, {d["down"]} down, {d["unknown"]} unknown, {d["maint"]} maintenance']
    text += [f"  - {n} ({ip or 'no IP'}) -- {t}" for n, ip, t in d["down_hosts"]]
    text += [f'Websites: {sites_up}/{len(d["sites"])} up', f'ISP/WAN: {wan_ok}/{len(d["wan"])} up']
    if d["nvr_rows"]:
        text.append(f"CCTV/NVR: {nvr_summary(d['nvr_rows'])[1]}")
        text += [f"  - {r['name']}: {r['status']} -- {r['detail']}" for r in d["nvr_rows"] if r["status"] != "OK"]
    text.append(f"Snapshot: {SNAPSHOT_URL}")
    return subject, body, "\n".join(text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="build the mail and print it, send nothing")
    ap.add_argument("--to", default=os.environ.get("STATUS_REPORT_EMAILS", ""))
    ap.add_argument("--html-out", help="with --dry-run, also write the HTML body to this file")
    ap.add_argument("--pdf-out", help="with --dry-run, also write the PDF attachment to this file")
    a = ap.parse_args()
    to = [x.strip() for x in a.to.split(",") if x.strip()]

    d = asyncio.run(collect())
    subject, body, text = build(d)
    stamp = datetime.now()
    pdf = build_pdf(d, stamp.strftime("%d %b %Y, %I:%M %p"))
    pdf_name = f"Full_Status_{stamp:%Y-%m-%d_%H%M}.pdf"
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, SMTP_FROM, ", ".join(to) or "(none)"
    msg.set_content(text)
    msg.add_alternative(body, subtype="html")
    msg.add_attachment(pdf, maintype="application", subtype="pdf", filename=pdf_name)

    if a.dry_run:
        print("DRY RUN -- nothing sent")
        print(f"SMTP   : {SMTP_HOST}:{SMTP_PORT} tls-name={SMTP_TLS_NAME} user={SMTP_USER or '-'} password={'set' if SMTP_PASSWORD else 'NOT SET'}")
        print(f"From   : {SMTP_FROM}\nTo     : {msg['To']}\nSubject: {subject}\nSize   : {len(msg.as_bytes())} bytes\n")
        print(text)
        print(f"Attach : {pdf_name} ({len(pdf)} bytes)")
        if a.pdf_out:
            open(a.pdf_out, "wb").write(pdf)
            print(f"PDF written to {a.pdf_out}")
        if a.html_out:
            open(a.html_out, "w").write(body)
            print(f"\nHTML written to {a.html_out}")
        return
    if not (SMTP_HOST and to):
        print("SMTP_HOST or recipients (--to / STATUS_REPORT_EMAILS) not set", file=sys.stderr)
        sys.exit(1)
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as s:
        s._host = SMTP_TLS_NAME  # starttls() uses this as the TLS server_hostname
        s.starttls(context=ssl.create_default_context())
        if SMTP_USER:
            s.login(SMTP_USER, SMTP_PASSWORD)
        s.send_message(msg)
    print(f"Sent full status mail to {', '.join(to)}")


if __name__ == "__main__":
    main()
