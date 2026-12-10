import io
from datetime import datetime
from xml.sax.saxutils import escape
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from reportlab.lib import colors
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
)
from reportlab.lib.enums import TA_CENTER, TA_LEFT


# Brand colors
PRIMARY = colors.HexColor("#3b82f6")
DARK_BG = colors.HexColor("#1e293b")
SUCCESS = colors.HexColor("#10b981")
DANGER = colors.HexColor("#ef4444")
WARNING = colors.HexColor("#f59e0b")
LIGHT_GRAY = colors.HexColor("#f1f5f9")
MID_GRAY = colors.HexColor("#64748b")


def generate_report_pdf(
    tenant_name: str,
    period: str,
    sla_entries: list[dict],
    overall_uptime: float,
    incidents: list[dict],
    tickets: list[dict],
    company_name: str = "Monitoring Portal",
    summary: dict | None = None,
    sla_perfect_count: int = 0,
    data_warning: str | None = None,
) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=2 * cm, rightMargin=2 * cm,
        topMargin=2 * cm, bottomMargin=2 * cm,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "Title", parent=styles["Title"],
        fontSize=22, textColor=PRIMARY, alignment=TA_CENTER, spaceAfter=6,
    )
    subtitle_style = ParagraphStyle(
        "Subtitle", fontSize=11, textColor=MID_GRAY, alignment=TA_CENTER, spaceAfter=20,
    )
    h2_style = ParagraphStyle(
        "H2", fontSize=14, textColor=DARK_BG, fontName="Helvetica-Bold", spaceBefore=16, spaceAfter=8,
    )
    body_style = ParagraphStyle("Body", fontSize=9, textColor=DARK_BG, leading=14)

    elements = []

    # ── Header ────────────────────────────────────────────────────────────────
    elements.append(Paragraph(company_name, title_style))
    elements.append(Paragraph(f"Infrastructure Report – {period}", subtitle_style))
    elements.append(Paragraph(f"Customer: <b>{tenant_name}</b>", subtitle_style))
    elements.append(HRFlowable(width="100%", thickness=2, color=PRIMARY))
    elements.append(Spacer(1, 0.4 * cm))

    if data_warning:
        warning_style = ParagraphStyle(
            "DataWarning", fontSize=9, textColor=WARNING, fontName="Helvetica-Bold",
            alignment=TA_CENTER, spaceAfter=12,
        )
        elements.append(Paragraph(f"⚠ {data_warning}", warning_style))

    # ── Executive Summary ────────────────────────────────────────────────────
    # A scannable "how did we do" before the raw tables -- this is the part
    # someone skimming the PDF actually reads.
    if summary:
        elements.append(Paragraph("✨ Executive Summary", h2_style))

        stat_style = ParagraphStyle("Stat", fontSize=15, fontName="Helvetica-Bold", textColor=DARK_BG, alignment=TA_CENTER)
        label_style = ParagraphStyle("StatLabel", fontSize=7.5, textColor=MID_GRAY, alignment=TA_CENTER, spaceBefore=2)

        def stat_cell(value, label):
            return [Paragraph(str(value), stat_style), Paragraph(label, label_style)]

        summary_data = [[
            stat_cell(f"{summary['overall_uptime']:.2f}%", "Overall Uptime"),
            stat_cell(summary["total_incidents"], "Incidents"),
            stat_cell(f"{summary['total_downtime_minutes']} min", "Total Downtime"),
            stat_cell(f"{summary['tickets_resolved']}/{summary['tickets_total']}", "Tickets Resolved"),
            stat_cell(summary["avg_resolve"], "Avg Resolution Time"),
            stat_cell(summary["avg_ack"], "Avg Time to Acknowledge"),
        ]]
        summary_table = Table(summary_data, colWidths=[2.83 * cm] * 6)
        summary_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), LIGHT_GRAY),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.white),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]))
        elements.append(summary_table)
        elements.append(Spacer(1, 0.3 * cm))

        if summary.get("ai_summary"):
            text = escape(summary["ai_summary"]).replace("\n", "<br/>")
            elements.append(Paragraph(text, ParagraphStyle(
                "AISummary", parent=body_style, fontSize=9.5, leading=14.5,
                backColor=LIGHT_GRAY, borderPadding=8, spaceBefore=4, spaceAfter=4,
            )))
            elements.append(Paragraph(
                "Summary written automatically by the portal's local AI from the figures in this report.",
                ParagraphStyle("AINote", fontSize=7, textColor=MID_GRAY, spaceBefore=6),
            ))
            elements.append(Spacer(1, 0.3 * cm))

        if summary.get("worst_host"):
            elements.append(Paragraph(
                f"⚠ Needs attention: <b>{summary['worst_host']}</b> was the least reliable host this period "
                f"at {summary['worst_host_uptime']:.2f}% uptime.",
                ParagraphStyle("Attention", fontSize=9.5, textColor=WARNING, fontName="Helvetica-Bold"),
            ))
        else:
            elements.append(Paragraph(
                "✅ Every host met the SLA target this period.",
                ParagraphStyle("Attention", fontSize=9.5, textColor=SUCCESS, fontName="Helvetica-Bold"),
            ))
        elements.append(Spacer(1, 0.5 * cm))

    # ── SLA Summary ───────────────────────────────────────────────────────────
    elements.append(Paragraph("📊 SLA Summary", h2_style))

    sla_color = SUCCESS if overall_uptime >= 99.9 else (WARNING if overall_uptime >= 99 else DANGER)

    if sla_entries:
        sla_data = [["Host / Service", "Uptime %", "Downtime (min)", "Incidents", "Status"]]
        for e in sla_entries:
            sla_data.append([
                e["host"],
                f"{e['uptime_pct']:.2f}%",
                str(e["downtime_minutes"]),
                str(e["incidents"]),
                e["status"].upper(),
            ])

        sla_table = Table(sla_data, colWidths=[6 * cm, 3 * cm, 3.5 * cm, 2.5 * cm, 3 * cm])
        sla_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), PRIMARY),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [LIGHT_GRAY, colors.white]),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
            ("ALIGN", (1, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        elements.append(sla_table)
    else:
        elements.append(Paragraph("✅ No hosts had any incidents this period.", body_style))

    if sla_perfect_count > 0:
        elements.append(Spacer(1, 0.15 * cm))
        elements.append(Paragraph(
            f"+ {sla_perfect_count} other host{'s' if sla_perfect_count != 1 else ''} at 100% uptime with no incidents this period.",
            ParagraphStyle("Perfect", fontSize=8, textColor=MID_GRAY, fontName="Helvetica-Oblique"),
        ))

    elements.append(Spacer(1, 0.3 * cm))
    elements.append(Paragraph(
        f"<b>Overall Uptime: {overall_uptime:.2f}%</b> for period: {period}",
        ParagraphStyle("SLASummary", fontSize=10, textColor=sla_color, fontName="Helvetica-Bold"),
    ))
    elements.append(Spacer(1, 0.5 * cm))

    # ── Recent Incidents ──────────────────────────────────────────────────────
    elements.append(HRFlowable(width="100%", thickness=1, color=LIGHT_GRAY))
    elements.append(Paragraph("🚨 Recent Incidents", h2_style))

    if incidents:
        inc_data = [["Host", "Problem", "Severity", "Started", "Duration"]]
        for i in incidents[:20]:
            inc_data.append([
                i.get("host", "—"),
                i.get("problem", "—")[:50],
                i.get("severity", "—"),
                i.get("started_at", "—")[:16],
                i.get("duration", "—"),
            ])
        inc_table = Table(inc_data, colWidths=[4 * cm, 6 * cm, 2.5 * cm, 3.5 * cm, 2 * cm])
        inc_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), DARK_BG),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 7.5),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [LIGHT_GRAY, colors.white]),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        elements.append(inc_table)
    else:
        elements.append(Paragraph("✅ No incidents recorded in this period.", body_style))

    elements.append(Spacer(1, 0.5 * cm))

    # ── Ticket Summary ────────────────────────────────────────────────────────
    elements.append(HRFlowable(width="100%", thickness=1, color=LIGHT_GRAY))
    elements.append(Paragraph("🎫 Ticket Summary", h2_style))

    if tickets:
        tkt_data = [["ID", "Title", "Status", "Priority", "Created", "Resolved In"]]
        for t in tickets[:20]:
            tkt_data.append([
                f"#{t.get('id', '')}",
                str(t.get("title", "—"))[:40],
                t.get("status", "—"),
                t.get("priority", "—"),
                str(t.get("created_at", "—"))[:16],
                t.get("resolved_in", "—"),
            ])
        tkt_table = Table(tkt_data, colWidths=[1.3 * cm, 5.5 * cm, 2.5 * cm, 2.2 * cm, 3 * cm, 2.5 * cm])
        tkt_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), DARK_BG),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 7.5),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [LIGHT_GRAY, colors.white]),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        elements.append(tkt_table)
    else:
        elements.append(Paragraph("No tickets found for this period.", body_style))

    # ── Footer ────────────────────────────────────────────────────────────────
    elements.append(Spacer(1, 1 * cm))
    elements.append(HRFlowable(width="100%", thickness=1, color=PRIMARY))
    elements.append(Paragraph(
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')} | {company_name}",
        ParagraphStyle("Footer", fontSize=7, textColor=MID_GRAY, alignment=TA_CENTER, spaceBefore=6),
    ))

    doc.build(elements)
    return buffer.getvalue()


def _fmt_uptime(sec):
    if sec is None:
        return "-"
    d, h = sec // 86400, (sec % 86400) // 3600
    return f"{d}d {h}h" if d else f"{h}h {(sec % 3600) // 60}m"


def generate_nvr_pdf(rows: list[dict], tenant_name: str, company_name: str = "Monitoring Portal") -> bytes:
    """CCTV / NVR status report -- same columns as the dashboard card."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=1.5 * cm, rightMargin=1.5 * cm,
        topMargin=1.5 * cm, bottomMargin=1.5 * cm,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("Title", parent=styles["Title"], fontSize=20, textColor=PRIMARY, alignment=TA_CENTER, spaceAfter=4)
    subtitle_style = ParagraphStyle("Subtitle", fontSize=10, textColor=MID_GRAY, alignment=TA_CENTER, spaceAfter=12)
    cell = ParagraphStyle("Cell", fontSize=8.5, textColor=DARK_BG, leading=11)

    ok = [r for r in rows if r["state"] == "ok"]
    issues = [r for r in ok if r["channels_online"] < r["channels_total"]
              or r["recording_active"] < r["recording_total"] or any(x != "ok" for x in r["hdd"])]
    elements = [
        Paragraph(company_name, title_style),
        Paragraph("CCTV / NVR Status Report", subtitle_style),
        Paragraph(f"Customer: <b>{tenant_name}</b> &nbsp;&nbsp; Generated: {datetime.now().strftime('%d %b %Y, %I:%M %p')}", subtitle_style),
        Paragraph(f"Total NVRs: <b>{len(rows)}</b> &nbsp;|&nbsp; Healthy: <b>{len(ok) - len(issues)}</b> "
                  f"&nbsp;|&nbsp; Need attention: <b>{len(issues)}</b> &nbsp;|&nbsp; No data: <b>{len(rows) - len(ok)}</b>", subtitle_style),
        HRFlowable(width="100%", color=LIGHT_GRAY, spaceAfter=10),
    ]

    data = [["NVR", "Uptime", "Online", "Offline", "Recording", "Not Rec.", "HDD"]]
    style_cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), DARK_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT_GRAY]),
    ]

    def count_color(v, t):
        return SUCCESS if v == t else DANGER if v == 0 else WARNING

    for idx, r in enumerate(rows, start=1):
        if r["state"] != "ok":
            label = "Login failed" if r["state"] == "auth_failed" else ("Port closed" if r.get("ping") else "Unreachable")
            data.append([Paragraph(r["name"], cell), label, "", "", "", "", ""])
            style_cmds += [("SPAN", (1, idx), (-1, idx)),
                           ("TEXTCOLOR", (1, idx), (1, idx), WARNING if r["state"] == "auth_failed" else DANGER)]
            continue
        on = f'{r["channels_online"]}/{r["channels_total"]}' if r["channels_total"] else "-"
        rec = f'{r["recording_active"]}/{r["recording_total"]}' if r["recording_total"] else "-"
        off = r["channels_total"] - r["channels_online"]
        norec = r["recording_total"] - r["recording_active"]
        hdd = ", ".join("OK" if x == "ok" else x for x in r["hdd"]) or "-"
        data.append([Paragraph(r["name"], cell), _fmt_uptime(r["uptime_seconds"]), on,
                     str(off) if r["channels_total"] else "-", rec,
                     str(norec) if r["recording_total"] else "-", hdd])
        if r["channels_total"]:
            style_cmds.append(("TEXTCOLOR", (2, idx), (2, idx), count_color(r["channels_online"], r["channels_total"])))
            style_cmds.append(("TEXTCOLOR", (3, idx), (3, idx), SUCCESS if off == 0 else DANGER))
        if r["recording_total"]:
            style_cmds.append(("TEXTCOLOR", (4, idx), (4, idx), count_color(r["recording_active"], r["recording_total"])))
            style_cmds.append(("TEXTCOLOR", (5, idx), (5, idx), SUCCESS if norec == 0 else DANGER))
        if r["hdd"]:
            style_cmds.append(("TEXTCOLOR", (6, idx), (6, idx), SUCCESS if all(x == "ok" for x in r["hdd"]) else DANGER))

    table = Table(data, colWidths=[5.2 * cm, 2.0 * cm, 1.7 * cm, 1.6 * cm, 2.0 * cm, 1.7 * cm, 3.8 * cm], repeatRows=1)
    table.setStyle(TableStyle(style_cmds))
    elements.append(table)

    # Camera-level exceptions: every offline / not-recording camera by name
    problems = [[Paragraph(r["name"], cell), c["channel"], Paragraph(c["name"], cell),
                 "Online" if c["online"] else "Offline" if c["online"] is False else "No data",
                 "Recording" if c["recording"] else "Not recording" if c["recording"] is False else "No data"]
                for r in ok for c in r.get("cameras", [])
                if c["online"] is False or c["recording"] is False]
    if problems:
        elements += [
            Spacer(1, 14),
            Paragraph(f"<b>Cameras offline / not recording ({len(problems)})</b>", cell),
            Spacer(1, 6),
        ]
        pdata = [["NVR", "Ch", "Camera", "Status", "Recording"]] + problems
        pstyle = [
            ("BACKGROUND", (0, 0), (-1, 0), DARK_BG),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8.5),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT_GRAY]),
        ]
        for i, row in enumerate(problems, start=1):
            pstyle.append(("TEXTCOLOR", (3, i), (3, i), SUCCESS if row[3] == "Online" else DANGER))
            pstyle.append(("TEXTCOLOR", (4, i), (4, i), SUCCESS if row[4] == "Recording" else DANGER))
        ptable = Table(pdata, colWidths=[5.0 * cm, 1.0 * cm, 5.6 * cm, 2.2 * cm, 4.2 * cm], repeatRows=1)
        ptable.setStyle(TableStyle(pstyle))
        elements.append(ptable)
    doc.build(elements)
    return buffer.getvalue()


def generate_sla_pdf(
    tenant_name: str,
    period: str,
    overall_uptime: float,
    sla_entries: list[dict],
    company_name: str = "Monitoring Portal",
    data_warning: str | None = None,
) -> bytes:
    """SLA-only PDF (the SLA page's Download PDF): every host, worst first --
    unlike generate_report_pdf(), which folds 100% hosts into one line."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=2 * cm, rightMargin=2 * cm,
        topMargin=2 * cm, bottomMargin=2 * cm,
        title=f"SLA Report - {period}",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "Title", parent=styles["Title"],
        fontSize=22, textColor=PRIMARY, alignment=TA_CENTER, spaceAfter=6,
    )
    subtitle_style = ParagraphStyle(
        "Subtitle", fontSize=11, textColor=MID_GRAY, alignment=TA_CENTER, spaceAfter=20,
    )
    cell_style = ParagraphStyle("Cell", fontSize=8, textColor=DARK_BG, leading=10)

    elements = [
        Paragraph(escape(company_name), title_style),
        Paragraph(f"SLA Report – {escape(period)}", subtitle_style),
        Paragraph(f"Customer: <b>{escape(tenant_name)}</b>", subtitle_style),
        HRFlowable(width="100%", thickness=2, color=PRIMARY),
        Spacer(1, 0.4 * cm),
    ]
    if data_warning:
        # Plain "Note:" -- Helvetica has no ⚠ glyph, it prints as a box.
        elements.append(Paragraph(f"Note: {escape(data_warning)}", ParagraphStyle(
            "DataWarning", fontSize=9, textColor=WARNING, fontName="Helvetica-Bold",
            alignment=TA_CENTER, spaceAfter=12,
        )))

    sla_color = SUCCESS if overall_uptime >= 99.9 else (WARNING if overall_uptime >= 99 else DANGER)
    below = sum(1 for e in sla_entries if e["uptime_pct"] < 99.9)
    elements.append(Paragraph(
        f"<b>Overall Uptime: {overall_uptime:.2f}%</b> across {len(sla_entries)} hosts "
        f"· {below} below 99.9%",
        ParagraphStyle("SLASummary", fontSize=11, textColor=sla_color, fontName="Helvetica-Bold", spaceAfter=10),
    ))

    data = [["Host / Service", "Uptime %", "Downtime (min)", "Incidents", "Status"]]
    for e in sla_entries:
        # Paragraph so long host names wrap instead of overflowing the cell.
        data.append([Paragraph(escape(e["host"]), cell_style), f"{e['uptime_pct']:.2f}%",
                     str(e["downtime_minutes"]), str(e["incidents"]), e["status"].upper()])
    table = Table(data, colWidths=[6 * cm, 3 * cm, 3.5 * cm, 2.5 * cm, 3 * cm], repeatRows=1)
    status_colors = {"EXCELLENT": SUCCESS, "GOOD": PRIMARY, "WARNING": WARNING, "CRITICAL": DANGER}
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), PRIMARY),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [LIGHT_GRAY, colors.white]),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    for row, e in enumerate(sla_entries, start=1):
        c = status_colors.get(e["status"].upper())
        if c:
            style += [("TEXTCOLOR", (4, row), (4, row), c), ("FONTNAME", (4, row), (4, row), "Helvetica-Bold")]
    table.setStyle(TableStyle(style))
    elements.append(table)

    elements.append(Spacer(1, 0.4 * cm))
    elements.append(Paragraph(
        "Uptime counts availability problems only (host/service unreachable), not performance alerts. "
        "Status: Excellent ≥ 99.9%, Good ≥ 99%, Warning ≥ 95%, Critical below 95%. "
        f"Generated {datetime.now().strftime('%d %b %Y %H:%M')}.",
        ParagraphStyle("Footer", fontSize=7.5, textColor=MID_GRAY, leading=10),
    ))

    doc.build(elements)
    return buffer.getvalue()


def generate_ticket_sla_pdf(
    tenant_name: str,
    report: dict,
    company_name: str = "Monitoring Portal",
    at_risk_used: float = 0.75,
) -> bytes:
    """Ticket SLA PDF (the SLA page's Ticket SLA tab): response and
    resolution adherence per severity, then every breached or open ticket."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=1.6 * cm, rightMargin=1.6 * cm,
        topMargin=2 * cm, bottomMargin=2 * cm,
        title=f"Ticket SLA Report - {report['period']}",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "Title", parent=styles["Title"],
        fontSize=22, textColor=PRIMARY, alignment=TA_CENTER, spaceAfter=6,
    )
    subtitle_style = ParagraphStyle(
        "Subtitle", fontSize=11, textColor=MID_GRAY, alignment=TA_CENTER, spaceAfter=20,
    )
    h2_style = ParagraphStyle("H2", fontSize=12, textColor=DARK_BG, fontName="Helvetica-Bold",
                              spaceBefore=14, spaceAfter=8)
    cell_style = ParagraphStyle("Cell", fontSize=7.5, textColor=DARK_BG, leading=9.5)
    fmt_pct = lambda p: "—" if p is None else f"{p:.2f}%"

    elements = [
        Paragraph(escape(company_name), title_style),
        Paragraph(f"Ticket SLA Report – {escape(report['period'])}", subtitle_style),
        Paragraph(f"Customer: <b>{escape(tenant_name)}</b>", subtitle_style),
        HRFlowable(width="100%", thickness=2, color=PRIMARY),
        Spacer(1, 0.4 * cm),
    ]
    if report.get("data_warning"):
        elements.append(Paragraph(f"Note: {escape(report['data_warning'])}", ParagraphStyle(
            "DataWarning", fontSize=9, textColor=WARNING, fontName="Helvetica-Bold",
            alignment=TA_CENTER, spaceAfter=12,
        )))

    rows = report["rows"]
    all_met = all(r["status"] != "breached" for r in rows)
    elements.append(Paragraph(
        f"<b>{report['total_tickets']} tickets</b> with SLA · response met "
        f"{fmt_pct(report['overall_response_pct'])} · resolution met {fmt_pct(report['overall_resolution_pct'])}",
        ParagraphStyle("Summary", fontSize=11, textColor=SUCCESS if all_met else DANGER,
                       fontName="Helvetica-Bold", spaceAfter=10),
    ))

    elements.append(Paragraph("SLA adherence by severity", h2_style))
    data = [["Severity", "Targets", "Tickets", "Response met", "Resolution met", "Required", "Status"]]
    for r in rows:
        data.append([
            Paragraph(f"<b>{escape(r['severity'])}</b><br/>{escape(r['sla_tier'])}", cell_style),
            Paragraph(f"Response {escape(r['response_target'])}<br/>Resolution {escape(r['resolution_target'])}", cell_style),
            str(r["tickets"]),
            Paragraph(f"<b>{fmt_pct(r['response_pct'])}</b><br/>{r['response_met']} met · "
                      f"{r['response_breached']} late · {r['response_pending']} open", cell_style),
            Paragraph(f"<b>{fmt_pct(r['resolution_pct'])}</b><br/>{r['resolution_met']} met · "
                      f"{r['resolution_breached']} late · {r['resolution_pending']} open", cell_style),
            f">= {r['adherence_target']:g}%",
            {"met": "MET", "breached": "BREACHED"}.get(r["status"], "NO DATA"),
        ])
    table = Table(data, colWidths=[1.8 * cm, 3.4 * cm, 1.6 * cm, 3.6 * cm, 3.6 * cm, 1.9 * cm, 2 * cm], repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), PRIMARY),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [LIGHT_GRAY, colors.white]),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("ALIGN", (2, 0), (2, -1), "CENTER"),
        ("ALIGN", (5, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    for i, r in enumerate(rows, start=1):
        c = {"met": SUCCESS, "breached": DANGER}.get(r["status"], MID_GRAY)
        style += [("TEXTCOLOR", (6, i), (6, i), c), ("FONTNAME", (6, i), (6, i), "Helvetica-Bold")]
    table.setStyle(TableStyle(style))
    elements.append(table)

    elements.append(Paragraph(
        f"Breached {report['breached_count']} · At risk {report['at_risk_count']} · "
        f"Paused {report['paused_count']} · On track {report['on_track_count']} · Met {report['met_count']}",
        ParagraphStyle("Counts", fontSize=9, textColor=DARK_BG, spaceBefore=10),
    ))

    # Every ticket that is not simply "met" -- the full list incl. met
    # tickets is in the CSV, which would run to hundreds of PDF pages.
    attention = [t for t in report["tickets"] if t["sla_state"] != "met"]
    elements.append(Paragraph(f"Breached and open tickets ({len(attention)})", h2_style))
    if not attention:
        elements.append(Paragraph("All tickets of this period met their SLA.",
                                  ParagraphStyle("None", fontSize=9, textColor=SUCCESS)))
    else:
        state_label = {"breached": "BREACHED", "at_risk": "AT RISK", "paused": "PAUSED", "on_track": "ON TRACK"}
        state_color = {"breached": DANGER, "at_risk": WARNING, "paused": MID_GRAY, "on_track": SUCCESS}
        dash = lambda v: escape(v) if v else "—"

        def mins(m):
            if m is None:
                return ""
            m = abs(m)
            return f"{m // 60}h {m % 60}m" if m >= 60 else f"{m}m"

        data = [["Ticket", "Title / SLA", "Status / owner", "Response", "Resolution",
                 "Last updated", "SLA state"]]
        for t in attention:
            if t["late_by_minutes"] is not None:
                extra = f"late {mins(t['late_by_minutes'])}"
            elif t["due_in_minutes"] is not None:
                extra = f"due in {mins(t['due_in_minutes'])}"
            else:
                extra = ""
            data.append([
                f"#{t['id']}",
                Paragraph(f"{escape(t['title'])}<br/><font color='#64748b'>{escape(t['severity'])} ({escape(t['sla_tier'])}) · "
                          f"Resp {escape(t['response_sla'])} · Resol {escape(t['resolution_sla'])}</font>", cell_style),
                Paragraph(escape(t["status"]) + (f"<br/>paused {mins(t['paused_minutes'])}"
                                                  if t["paused_minutes"] else "")
                          + f"<br/><font color='#64748b'>{escape(t['assigned_to'] or 'Unassigned')}"
                          + (f" / {escape(t['assigned_group'])}" if t["assigned_group"] else "") + "</font>",
                          cell_style),
                Paragraph(f"Due {dash(t['response_due'])}<br/>At {dash(t['responded_at'])}", cell_style),
                Paragraph(f"Due {dash(t['resolution_due'])}<br/>At {dash(t['resolved_at'])}"
                          + (f"<br/>by {escape(t['resolved_by'])}" if t.get("resolved_by") else ""), cell_style),
                Paragraph(f"{dash(t['last_updated'])}<br/>by {dash(t['last_updated_by'])}", cell_style),
                Paragraph(f"<b>{state_label[t['sla_state']]}</b><br/>{extra}", cell_style),
            ])
        table = Table(data, colWidths=[1.2 * cm, 4.6 * cm, 2.5 * cm, 2.5 * cm, 2.5 * cm, 2.5 * cm, 2.1 * cm],
                      repeatRows=1)
        style = [
            ("BACKGROUND", (0, 0), (-1, 0), DARK_BG),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 7.5),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [LIGHT_GRAY, colors.white]),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]
        for i, t in enumerate(attention, start=1):
            style.append(("TEXTCOLOR", (6, i), (6, i), state_color[t["sla_state"]]))
        table.setStyle(TableStyle(style))
        elements.append(table)

    elements.append(Spacer(1, 0.4 * cm))
    elements.append(Paragraph(
        "Each ticket is measured against its own GLPI deadlines on a 24x7 calendar (paused while Pending). "
        "Response = time until the ticket was taken into account; resolution = time until solved. "
        "Met % counts finished tickets only; open tickets within their deadline are shown as open. "
        f"At risk = more than {int(at_risk_used * 100)}% of the SLA time used. "
        "The CSV export lists every ticket, including met ones. "
        f"Data as of {report.get('generated_at') or datetime.now().strftime('%d %b %Y %H:%M')}.",
        ParagraphStyle("Footer", fontSize=7.5, textColor=MID_GRAY, leading=10),
    ))

    doc.build(elements)
    return buffer.getvalue()
