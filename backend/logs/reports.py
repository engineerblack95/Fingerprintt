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
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(colors.HexColor("#64748b"))
    canvas.drawString(
        12 * mm,
        8 * mm,
        "Fingerprint Access Control · Activity report · confidential access record",
    )
    canvas.drawRightString(
        landscape(A4)[0] - 12 * mm,
        8 * mm,
        f"Page {doc.page}",
    )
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
    """Render a landscape PDF report with summary metadata and filter legend."""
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
        topMargin=12 * mm,
        bottomMargin=15 * mm,
        title="Activity Report - Fingerprint Access Control",
        author="Fingerprint Access Control",
    )
    styles = getSampleStyleSheet()
    cell_style = styles["BodyText"].clone("ReportCell")
    cell_style.fontSize = 7.2
    cell_style.leading = 8.8
    small_style = ParagraphStyle(
        "ReportSmall", parent=styles["Normal"], fontSize=8, leading=10
    )
    heading_style = ParagraphStyle(
        "ReportHeading",
        parent=styles["Heading2"],
        fontSize=11,
        leading=14,
        textColor=colors.HexColor("#1e293b"),
        spaceBefore=4,
        spaceAfter=4,
    )

    generated = timezone.localtime().strftime("%A, %d %B %Y at %H:%M %Z")
    tz_name = str(timezone.get_current_timezone())
    story = [
        Paragraph("Fingerprint Access Control", styles["Title"]),
        Paragraph("Activity & Access Report", heading_style),
        Paragraph(
            f"Generated {escape(generated)} · Timezone: {escape(tz_name)} · "
            f"Source: live device events and buffered sync records",
            small_style,
        ),
        Paragraph(escape(_filter_summary(filters)), small_style),
        Spacer(1, 5),
    ]

    if truncated:
        story.append(
            Paragraph(
                f"<b>Note:</b> {counts_total} event(s) match the selected filters; "
                f"this PDF shows the first {MAX_PDF_ROWS}. Use the CSV export for "
                "the complete matching history.",
                styles["Italic"],
            )
        )
        story.append(Spacer(1, 4))

    summary_data = [
        [
            "Total matching",
            "Members",
            "Visitors",
            "Unknown",
            "Enrolled",
            "Included in PDF",
        ],
        [
            str(counts_total),
            str(counts.get("MEMBER", 0)),
            str(counts.get("VISITOR", 0)),
            str(counts.get("UNKNOWN", 0)),
            str(counts.get("ENROLLED", 0)),
            str(len(rows)),
        ],
    ]
    summary_table = Table(summary_data, colWidths=[38 * mm] * 6)
    summary_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2ff")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#3730a3")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(summary_table)
    story.append(Spacer(1, 5))
    story.append(Paragraph("Status legend", heading_style))
    story.append(Paragraph(escape(STATUS_LEGEND), small_style))
    story.append(Spacer(1, 6))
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
    for log in rows:
        contact_parts = [part for part in (_person_phone(log), _person_email(log)) if part]
        person_block = escape(_person_name(log))
        if _person_username(log):
            person_block += f"<br/><font size=6.3 color='#64748b'>@{escape(_person_username(log))}</font>"
        data.append(
            [
                Paragraph(escape(_timestamp_local(log)), cell_style),
                Paragraph(escape(log.get_status_display()), cell_style),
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
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 7.5),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.append(table)
    document.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)

    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{_filename("pdf")}"'
    return response
