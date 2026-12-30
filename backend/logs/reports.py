"""CSV and PDF exports for the entry-log activity report."""

import csv
import io
from datetime import timezone as datetime_timezone
from xml.sax.saxutils import escape

from django.db.models import Count
from django.http import HttpResponse
from django.utils import timezone

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

# Keep a single PDF bounded so a huge history cannot exhaust worker memory.
# CSV is streamed row-by-row and has no such limit.
MAX_PDF_ROWS = 3000

ROLE_LABELS = {"MEMBER": "Member", "VISITOR": "Visitor"}

STATUS_DESCRIPTIONS = {
    "MEMBER": "Authorized member granted access",
    "VISITOR": "Pre-enrolled visitor granted access",
    "UNKNOWN": "Unknown fingerprint / access denied",
    "ENROLLED": "System event: fingerprint enrolled on hardware",
}

STATUS_LEGEND = (
    "MEMBER = authorized family/staff granted access; "
    "VISITOR = pre-enrolled visitor granted access; "
    "UNKNOWN = no registered match, access denied (intruder alert); "
    "ENROLLED = system event recording a fingerprint enrollment, never a door entry."
)

PALETTE = {
    "ink": "#0f172a",
    "muted": "#64748b",
    "muted_light": "#94a3b8",
    "border": "#e2e8f0",
    "primary": "#4f46e5",
    "primary_dark": "#312e81",
    "primary_deep": "#1e1b4b",
    "primary_soft": "#eef2ff",
    "green": "#16a34a",
    "green_dark": "#15803d",
    "green_soft": "#f0fdf4",
    "blue": "#2563eb",
    "blue_dark": "#1d4ed8",
    "blue_soft": "#eff6ff",
    "red": "#dc2626",
    "red_dark": "#b91c1c",
    "red_soft": "#fef2f2",
    "amber": "#d97706",
    "amber_dark": "#b45309",
    "amber_soft": "#fffbeb",
}

STATUS_STYLE = {
    "MEMBER": {
        "color": PALETTE["green"],
        "dark": PALETTE["green_dark"],
        "soft": PALETTE["green_soft"],
    },
    "VISITOR": {
        "color": PALETTE["blue"],
        "dark": PALETTE["blue_dark"],
        "soft": PALETTE["blue_soft"],
    },
    "UNKNOWN": {
        "color": PALETTE["red"],
        "dark": PALETTE["red_dark"],
        "soft": PALETTE["red_soft"],
    },
    "ENROLLED": {
        "color": PALETTE["amber"],
        "dark": PALETTE["amber_dark"],
        "soft": PALETTE["amber_soft"],
    },
}


def _hex(value: str):
    return colors.HexColor(value)


def _person_name(log) -> str:
    if log.member_id and log.member:
        return log.member.full_name
    if log.member_name:
        return log.member_name
    return "Unknown person" if log.status == "UNKNOWN" else "—"


def _person_username(log) -> str:
    if log.member_id and log.member:
        return log.member.username
    return log.member_username or ""


def _person_role(log) -> str:
    if log.member_id and log.member:
        return log.member.get_role_display()
    return ROLE_LABELS.get(log.member_role, log.member_role or "—")


def _person_phone(log) -> str:
    if log.member_id and log.member:
        return log.member.phone_number or ""
    return ""


def _person_email(log) -> str:
    if log.member_id and log.member:
        return log.member.email or ""
    return ""


def _timestamp_local(log) -> str:
    return timezone.localtime(log.timestamp).strftime("%Y-%m-%d %H:%M:%S")


def _timestamp_utc(log) -> str:
    return timezone.localtime(log.timestamp, datetime_timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def _source(log) -> str:
    return "Buffered sync" if log.synced_from_device else "Live report"


def _description(log) -> str:
    if log.status == "ENROLLED":
        slot = log.hardware_slot if log.hardware_slot is not None else "?"
        return f"Fingerprint enrolled in sensor slot {slot} (system event, not an entry)."
    if log.status == "UNKNOWN":
        return "Unknown fingerprint did not match any registered person. Access denied."
    name = _person_name(log)
    if log.status == "VISITOR":
        return f"Pre-enrolled visitor {name} entered and was granted access."
    return f"Registered member {name} entered and was granted access."


def _notification_status(log) -> str:
    return "Owner alert sent" if log.notification_sent_at else "No alert sent"


def _filename(extension: str) -> str:
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
    return f"activity-report-{stamp}.{extension}"


def build_csv_response(logs) -> HttpResponse:
    """Stream a UTF-8 (BOM) CSV that opens cleanly in Excel."""
    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "Timestamp (local)",
            "Timestamp (UTC)",
            "Status",
            "Access result / description",
            "Person",
            "Username",
            "Role",
            "Phone",
            "Email",
            "Device",
            "Device ID",
            "Hardware slot",
            "Source",
            "Notification",
        ]
    )
    tz_name = str(timezone.get_current_timezone())
    for log in logs.iterator():
        writer.writerow(
            [
                f"{_timestamp_local(log)} ({tz_name})",
                _timestamp_utc(log),
                log.get_status_display(),
                _description(log),
                _person_name(log),
                _person_username(log),
                _person_role(log),
                _person_phone(log),
                _person_email(log),
                log.device.location_name,
                log.device.device_id,
                log.hardware_slot if log.hardware_slot is not None else "",
                _source(log),
                _notification_status(log),
            ]
        )

    response = HttpResponse(buffer.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{_filename("csv")}"'
    return response


def _draw_footer(canvas, doc):
    canvas.saveState()
    page_width, page_height = landscape(A4)
    margin = 12 * mm

    # Thin branded rule above the footer.
    canvas.setStrokeColor(_hex(PALETTE["border"]))
    canvas.setLineWidth(0.6)
    canvas.line(margin, 12.5 * mm, page_width - margin, 12.5 * mm)

    # Small running header on continuation pages.
    if doc.page > 1:
        canvas.setFont("Helvetica-Bold", 7.2)
        canvas.setFillColor(_hex(PALETTE["primary_dark"]))
        canvas.drawString(
            margin,
            page_height - 8.2 * mm,
            "FINGERPRINT ACCESS CONTROL  ·  ACTIVITY & ACCESS REPORT",
        )
        canvas.setStrokeColor(_hex(PALETTE["primary"]))
        canvas.setLineWidth(0.7)
        canvas.line(margin, page_height - 9.8 * mm, page_width - margin, page_height - 9.8 * mm)

    canvas.setFont("Helvetica", 7.3)
    canvas.setFillColor(_hex(PALETTE["muted"]))
    canvas.drawString(
        margin,
        8 * mm,
        "Fingerprint Access Control  ·  Activity report  ·  Confidential access record",
    )

    page_label = f"Page {doc.page}"
    canvas.setFont("Helvetica-Bold", 7.3)
    page_width_text = canvas.stringWidth(page_label, "Helvetica-Bold", 7.3)
    pill_x = page_width - margin - page_width_text - 9
    canvas.setFillColor(_hex(PALETTE["primary_soft"]))
    canvas.setStrokeColor(_hex("#c7d2fe"))
    canvas.roundRect(pill_x - 4, 6.4 * mm, page_width_text + 14, 5.6 * mm, 2.8 * mm, stroke=1, fill=1)
    canvas.setFillColor(_hex(PALETTE["primary_dark"]))
    canvas.drawString(pill_x, 8 * mm, page_label)
    canvas.restoreState()


def _filter_summary(params) -> str:
    if not params:
        return "Filters: none (all recorded activity)"
    labels = {
        "status": "Status",
        "date_from": "From",
        "date_to": "To",
        "device": "Device ID",
        "member": "Member ID",
        "synced": "Buffered only",
        "search": "Search",
    }
    parts = []
    for key, value in params.items():
        if not value:
            continue
        label = labels.get(key, key.replace("_", " ").title())
        parts.append(f"{label}: {value}")
    return "Filters: " + (", ".join(parts) if parts else "none (all recorded activity)")


def build_pdf_response(logs, filters=None) -> HttpResponse:
    """Render a branded, color-coded landscape PDF activity report."""
    all_rows = list(logs[: MAX_PDF_ROWS + 1])
    truncated = len(all_rows) > MAX_PDF_ROWS
    rows = all_rows[:MAX_PDF_ROWS]

    counts = {}
    try:
        for row in logs.values("status").annotate(count=Count("id")):
            counts[row["status"]] = row["count"]
        counts_total = logs.count()
    except Exception:  # pragma: no cover - sliced queryset fallback
        for row in rows:
            counts[row.status] = counts.get(row.status, 0) + 1
        counts_total = len(rows)

    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=13 * mm,
        bottomMargin=17 * mm,
        title="Activity Report - Fingerprint Access Control",
        author="Fingerprint Access Control",
    )
    content_width = landscape(A4)[0] - 24 * mm
    styles = getSampleStyleSheet()

    cell_style = styles["BodyText"].clone("ReportCell")
    cell_style.fontSize = 7.2
    cell_style.leading = 8.8
    cell_style.textColor = _hex(PALETTE["ink"])

    small_style = ParagraphStyle(
        "ReportSmall",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=_hex(PALETTE["muted"]),
    )
    heading_style = ParagraphStyle(
        "ReportHeading",
        parent=styles["Heading2"],
        fontSize=11,
        leading=14,
        textColor=_hex(PALETTE["primary_dark"]),
        spaceBefore=4,
        spaceAfter=4,
    )
    header_title_style = ParagraphStyle(
        "HeaderTitle",
        parent=styles["Normal"],
        fontSize=20,
        leading=22,
        textColor=colors.white,
    )
    header_eyebrow_style = ParagraphStyle(
        "HeaderEyebrow",
        parent=styles["Normal"],
        fontSize=7.5,
        leading=10,
        textColor=_hex("#c7d2fe"),
    )
    header_sub_style = ParagraphStyle(
        "HeaderSub",
        parent=styles["Normal"],
        fontSize=8,
        leading=10.5,
        textColor=_hex("#e0e7ff"),
    )
    header_badge_style = ParagraphStyle(
        "HeaderBadge",
        parent=styles["Normal"],
        fontSize=7.5,
        leading=10,
        alignment=2,
        textColor=_hex("#c7d2fe"),
    )
    card_style = ParagraphStyle(
        "ReportCard",
        parent=styles["Normal"],
        fontSize=7,
        leading=8.5,
        textColor=_hex(PALETTE["muted"]),
    )
    legend_style = ParagraphStyle(
        "ReportLegend",
        parent=styles["Normal"],
        fontSize=6.9,
        leading=8.6,
        textColor=_hex("#475569"),
    )
    note_style = ParagraphStyle(
        "ReportNote",
        parent=styles["Normal"],
        fontSize=7.8,
        leading=10,
        textColor=_hex(PALETTE["amber_dark"]),
    )

    generated = timezone.localtime().strftime("%A, %d %B %Y at %H:%M %Z")
    tz_name = str(timezone.get_current_timezone())

    # Branded header band.
    header = Table(
        [
            [
                [
                    Paragraph("SMART ENTRY SYSTEM  ·  ACCESS INTELLIGENCE", header_eyebrow_style),
                    Paragraph("Activity &amp; Access Report", header_title_style),
                    Paragraph(
                        f"Fingerprint Access Control  ·  Generated {escape(generated)}  ·  "
                        f"Timezone: {escape(tz_name)}",
                        header_sub_style,
                    ),
                ],
                [
                    Paragraph("<b>CONFIDENTIAL</b>", header_badge_style),
                    Paragraph("Access record", header_badge_style),
                ],
            ]
        ],
        colWidths=[content_width - 42 * mm, 42 * mm],
    )
    header.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _hex(PALETTE["primary_deep"])),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (0, 0), 14),
                ("RIGHTPADDING", (0, 0), (0, 0), 8),
                ("LEFTPADDING", (1, 0), (1, 0), 8),
                ("RIGHTPADDING", (1, 0), (1, 0), 14),
                ("TOPPADDING", (0, 0), (-1, -1), 11),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 11),
                ("LINEBELOW", (0, 0), (-1, -1), 2.2, _hex(PALETTE["primary"])),
                ("LINEBEFORE", (1, 0), (1, 0), 0.6, _hex("#4338ca")),
            ]
        )
    )

    story = [header, Spacer(1, 9)]

    # Filter / scope strip.
    filter_table = Table(
        [
            [
                Paragraph(
                    f"<b>Scope</b>  ·  {escape(_filter_summary(filters))}",
                    ParagraphStyle(
                        "FilterStrip",
                        parent=styles["Normal"],
                        fontSize=7.8,
                        leading=10,
                        textColor=_hex(PALETTE["primary_dark"]),
                    ),
                ),
                Paragraph(
                    f"<b>{counts_total}</b> matching event(s)  ·  "
                    f"{len(rows)} included in this PDF  ·  Source: live device events "
                    "and buffered sync records",
                    ParagraphStyle(
                        "FilterStripRight",
                        parent=styles["Normal"],
                        fontSize=7.5,
                        leading=10,
                        alignment=2,
                        textColor=_hex(PALETTE["muted"]),
                    ),
                ),
            ]
        ],
        colWidths=[content_width * 0.55, content_width * 0.45],
    )
    filter_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _hex("#f8fafc")),
                ("BOX", (0, 0), (-1, -1), 0.5, _hex(PALETTE["border"])),
                ("LINEBEFORE", (0, 0), (0, 0), 3, _hex(PALETTE["primary"])),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (0, 0), 10),
                ("RIGHTPADDING", (0, 0), (0, 0), 8),
                ("LEFTPADDING", (1, 0), (1, 0), 8),
                ("RIGHTPADDING", (1, 0), (1, 0), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    story.append(filter_table)
    story.append(Spacer(1, 8))

    if truncated:
        truncation = Table(
            [
                [
                    Paragraph(
                        f"<b>Partial report:</b> {counts_total} event(s) match the selected "
                        f"filters; this PDF shows the first {MAX_PDF_ROWS}. Use the CSV "
                        "export for the complete matching history.",
                        note_style,
                    )
                ]
            ],
            colWidths=[content_width],
        )
        truncation.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), _hex(PALETTE["amber_soft"])),
                    ("BOX", (0, 0), (-1, -1), 0.5, _hex("#fcd34d")),
                    ("LINEBEFORE", (0, 0), (0, 0), 3, _hex(PALETTE["amber"])),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )
        story.append(truncation)
        story.append(Spacer(1, 8))

    # Summary cards.
    cards = [
        ("Total matching", counts_total, "All activity rows", PALETTE["primary_dark"], PALETTE["primary_soft"], PALETTE["primary"]),
        ("Members", counts.get("MEMBER", 0), "Access granted", PALETTE["green_dark"], PALETTE["green_soft"], PALETTE["green"]),
        ("Visitors", counts.get("VISITOR", 0), "Access granted", PALETTE["blue_dark"], PALETTE["blue_soft"], PALETTE["blue"]),
        ("Unknown", counts.get("UNKNOWN", 0), "Access denied", PALETTE["red_dark"], PALETTE["red_soft"], PALETTE["red"]),
        ("Enrolled", counts.get("ENROLLED", 0), "Fingerprints stored", PALETTE["amber_dark"], PALETTE["amber_soft"], PALETTE["amber"]),
        ("Included in PDF", len(rows), "Rows shown below", PALETTE["ink"], "#f8fafc", "#64748b"),
    ]
    card_cells = []
    for label, value, hint, value_color, soft, accent in cards:
        card_cells.append(
            Paragraph(
                f"<font size='6.8' color='{PALETTE['muted']}'><b>{escape(label.upper())}</b></font><br/>"
                f"<font size='19' color='{value_color}'><b>{value}</b></font><br/>"
                f"<font size='6.4' color='{PALETTE['muted_light']}'>{escape(hint)}</font>",
                card_style,
            )
        )
    card_width = content_width / 6
    summary_table = Table([card_cells], colWidths=[card_width] * 6)
    summary_style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOX", (0, 0), (-1, -1), 0.5, _hex(PALETTE["border"])),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, _hex(PALETTE["border"])),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]
    for idx, card in enumerate(cards):
        summary_style.append(("BACKGROUND", (idx, 0), (idx, 0), _hex(card[4])))
        summary_style.append(("LINEABOVE", (idx, 0), (idx, 0), 2.4, _hex(card[5])))
    summary_table.setStyle(TableStyle(summary_style))
    story.append(summary_table)
    story.append(Spacer(1, 9))

    # Activity mix colour strip + legend cards.
    mix_segments = [
        (status, counts.get(status, 0))
        for status in ("MEMBER", "VISITOR", "UNKNOWN", "ENROLLED")
        if counts.get(status, 0) > 0
    ]
    if counts_total and mix_segments:
        bar_widths = [content_width * count / counts_total for _status, count in mix_segments]
        mix_bar = Table(
            [["" for _ in mix_segments]],
            colWidths=bar_widths,
            rowHeights=[4.5 * mm],
        )
        mix_style = [
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ("BOX", (0, 0), (-1, -1), 0.4, colors.white),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.white),
        ]
        for idx, (status, _count) in enumerate(mix_segments):
            mix_style.append(
                ("BACKGROUND", (idx, 0), (idx, 0), _hex(STATUS_STYLE[status]["color"]))
            )
        mix_bar.setStyle(TableStyle(mix_style))
        story.append(mix_bar)
        story.append(Spacer(1, 7))

    legend_cells = []
    for status in ("MEMBER", "VISITOR", "UNKNOWN", "ENROLLED"):
        count = counts.get(status, 0)
        percent = round((count / counts_total) * 100) if counts_total else 0
        meta = STATUS_STYLE[status]
        legend_cells.append(
            Paragraph(
                f"<font color='{meta['dark']}'><b>{escape(status.title())}  ·  {count} ({percent}%)</b></font><br/>"
                f"{escape(STATUS_DESCRIPTIONS[status])}",
                legend_style,
            )
        )
    legend_table = Table([legend_cells], colWidths=[content_width / 4] * 4)
    legend_style_cmds = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOX", (0, 0), (-1, -1), 0.5, _hex(PALETTE["border"])),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, _hex(PALETTE["border"])),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]
    for idx, status in enumerate(("MEMBER", "VISITOR", "UNKNOWN", "ENROLLED")):
        meta = STATUS_STYLE[status]
        legend_style_cmds.append(("BACKGROUND", (idx, 0), (idx, 0), _hex(meta["soft"])))
        legend_style_cmds.append(("LINEABOVE", (idx, 0), (idx, 0), 2, _hex(meta["color"])))
    legend_table.setStyle(TableStyle(legend_style_cmds))
    story.append(legend_table)
    story.append(Spacer(1, 6))
    story.append(Paragraph(escape(STATUS_LEGEND), small_style))
    story.append(Spacer(1, 8))
    story.append(Paragraph("Detailed event log", heading_style))

    data = [
        [
            "Timestamp (local)",
            "Status",
            "Person / username",
            "Role",
            "Contact",
            "Device",
            "Source",
            "Slot",
            "Description",
        ]
    ]
    row_statuses = []
    for log in rows:
        contact_parts = [part for part in (_person_phone(log), _person_email(log)) if part]
        person_block = escape(_person_name(log))
        if _person_username(log):
            person_block += (
                f"<br/><font size=6.3 color='{PALETTE['muted']}'>"
                f"@{escape(_person_username(log))}</font>"
            )
        status_meta = STATUS_STYLE.get(log.status, STATUS_STYLE["MEMBER"])
        status_block = (
            f"<font color='{status_meta['dark']}'><b>"
            f"{escape(log.get_status_display())}</b></font>"
        )
        row_statuses.append(log.status)
        data.append(
            [
                Paragraph(escape(_timestamp_local(log)), cell_style),
                Paragraph(status_block, cell_style),
                Paragraph(person_block, cell_style),
                Paragraph(escape(_person_role(log)), cell_style),
                Paragraph(escape(" · ".join(contact_parts) or "—"), cell_style),
                Paragraph(
                    escape(f"{log.device.location_name} ({log.device.device_id})"),
                    cell_style,
                ),
                Paragraph(escape(_source(log)), cell_style),
                Paragraph(
                    escape(
                        str(log.hardware_slot)
                        if log.hardware_slot is not None
                        else "—"
                    ),
                    cell_style,
                ),
                Paragraph(escape(_description(log)), cell_style),
            ]
        )

    table = Table(
        data,
        repeatRows=1,
        colWidths=[
            25 * mm,
            18 * mm,
            34 * mm,
            16 * mm,
            35 * mm,
            38 * mm,
            20 * mm,
            11 * mm,
            76 * mm,
        ],
    )
    table_cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), _hex(PALETTE["primary_dark"])),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 7.5),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 1.2, _hex(PALETTE["primary"])),
        ("LINEBELOW", (0, 1), (-1, -1), 0.35, _hex(PALETTE["border"])),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, _hex("#f8fafc")]),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
    ]
    for idx, status in enumerate(row_statuses, start=1):
        meta = STATUS_STYLE.get(status, STATUS_STYLE["MEMBER"])
        table_cmds.append(("BACKGROUND", (1, idx), (1, idx), _hex(meta["soft"])))
        table_cmds.append(("LINEBEFORE", (1, idx), (1, idx), 1.6, _hex(meta["color"])))
    table.setStyle(TableStyle(table_cmds))
    story.append(table)
    document.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)

    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{_filename("pdf")}"'
    return response
