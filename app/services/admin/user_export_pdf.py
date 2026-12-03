"""Render the allow-listed customer export as a readable PDF artifact."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from html import escape
from io import BytesIO
from pathlib import Path
from typing import Any

import reportlab
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    LongTable,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

_AMBER = colors.HexColor("#F5A800")
_INK = colors.HexColor("#1D1A17")
_MUTED = colors.HexColor("#6F675F")
_LINE = colors.HexColor("#DDD7CF")
_PAPER = colors.HexColor("#FAF8F5")
_TEAL = colors.HexColor("#19766D")


def _register_fonts() -> None:
    fonts = Path(reportlab.__file__).parent / "fonts"
    if "InroadSans" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("InroadSans", fonts / "Vera.ttf"))
        pdfmetrics.registerFont(TTFont("InroadSansBold", fonts / "VeraBd.ttf"))


def _label(value: str) -> str:
    return value.replace("_", " ").replace(".", " / ").strip().title()


def _scalar(value: Any) -> str:
    if value is None:
        return "Not provided"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, datetime):
        return value.astimezone(UTC).strftime("%d %b %Y, %H:%M:%S UTC")
    return str(value)


def _flatten(value: Any, *, path: str) -> list[tuple[str, Any]]:
    """Flatten nested JSON into small rows so long records can paginate safely."""
    if isinstance(value, Mapping):
        if not value:
            return [(path, "No details")]
        rows: list[tuple[str, Any]] = []
        for key, item in value.items():
            rows.extend(_flatten(item, path=f"{path}.{key}"))
        return rows
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        if not value:
            return [(path, "None")]
        rows = []
        for index, item in enumerate(value, start=1):
            rows.extend(_flatten(item, path=f"{path}.{index}"))
        return rows
    return [(path, value)]


def _record_table(record: Mapping[str, Any], styles: dict[str, ParagraphStyle]) -> Table:
    flattened = [row for key, value in record.items() for row in _flatten(value, path=str(key))]
    rows = [
        [
            Paragraph(escape(_label(path)), styles["field_label"]),
            Paragraph(escape(_scalar(value)), styles["field_value"]),
        ]
        for path, value in flattened
    ]
    if not rows:
        rows = [
            [
                Paragraph("Record", styles["field_label"]),
                Paragraph("No details", styles["field_value"]),
            ]
        ]
    table = LongTable(
        rows,
        colWidths=[46 * mm, 119 * mm],
        hAlign="LEFT",
        repeatRows=0,
        splitByRow=1,
        splitInRow=1,
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _PAPER),
                ("BOX", (0, 0), (-1, -1), 0.6, _LINE),
                ("INNERGRID", (0, 0), (-1, -1), 0.35, _LINE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    return table


def render_user_data_export_pdf(payload: Mapping[str, Any], *, user_id: str) -> bytes:
    """Build a paginated, complete PDF from the canonical safe export payload."""
    _register_fonts()
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=20 * mm,
        leftMargin=20 * mm,
        topMargin=24 * mm,
        bottomMargin=22 * mm,
        title="Inroad customer data export",
        author="Inroad Admin",
        subject="One-time customer data export",
    )
    sample = getSampleStyleSheet()
    styles = {
        "title": ParagraphStyle(
            "InroadTitle",
            parent=sample["Title"],
            fontName="InroadSansBold",
            fontSize=23,
            leading=29,
            textColor=_INK,
            alignment=TA_LEFT,
            spaceAfter=5 * mm,
        ),
        "eyebrow": ParagraphStyle(
            "InroadEyebrow",
            parent=sample["Normal"],
            fontName="InroadSansBold",
            fontSize=8,
            leading=11,
            textColor=_AMBER,
            tracking=1.2,
        ),
        "section": ParagraphStyle(
            "InroadSection",
            parent=sample["Heading2"],
            fontName="InroadSansBold",
            fontSize=14,
            leading=18,
            textColor=_INK,
            spaceBefore=5 * mm,
            spaceAfter=3 * mm,
        ),
        "record": ParagraphStyle(
            "InroadRecord",
            parent=sample["Heading3"],
            fontName="InroadSansBold",
            fontSize=10,
            leading=14,
            textColor=_TEAL,
            spaceBefore=3 * mm,
            spaceAfter=2 * mm,
        ),
        "body": ParagraphStyle(
            "InroadBody",
            parent=sample["BodyText"],
            fontName="InroadSans",
            fontSize=9,
            leading=14,
            textColor=_MUTED,
        ),
        "field_label": ParagraphStyle(
            "InroadFieldLabel",
            parent=sample["BodyText"],
            fontName="InroadSansBold",
            fontSize=8,
            leading=12,
            textColor=_MUTED,
        ),
        "field_value": ParagraphStyle(
            "InroadFieldValue",
            parent=sample["BodyText"],
            fontName="InroadSans",
            fontSize=8.5,
            leading=13,
            textColor=_INK,
        ),
        "footer": ParagraphStyle(
            "InroadFooter",
            parent=sample["BodyText"],
            fontName="InroadSans",
            fontSize=7,
            leading=9,
            textColor=_MUTED,
            alignment=TA_CENTER,
        ),
    }

    generated_at = datetime.now(UTC).strftime("%d %b %Y, %H:%M UTC")
    story: list[Any] = [
        Paragraph("INROAD · CUSTOMER RECORD", styles["eyebrow"]),
        Spacer(1, 2 * mm),
        Paragraph("Customer data export", styles["title"]),
        Paragraph(
            f"Generated {escape(generated_at)} · Account reference {escape(user_id)}",
            styles["body"],
        ),
        Spacer(1, 4 * mm),
        HRFlowable(width="100%", thickness=1, color=_AMBER),
        Spacer(1, 3 * mm),
        Paragraph(
            "This document contains the complete allow-listed customer record available to "
            "Inroad. Security credentials, password hashes, OAuth identifiers, and encrypted "
            "provider keys are intentionally excluded.",
            styles["body"],
        ),
    ]

    sections = list(payload.items())
    for section_index, (section_name, value) in enumerate(sections):
        if section_index and section_index % 4 == 0:
            story.append(PageBreak())
        story.append(Paragraph(escape(_label(str(section_name))), styles["section"]))
        if isinstance(value, Mapping):
            story.append(_record_table(value, styles))
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            if not value:
                story.append(Paragraph("No records", styles["body"]))
            for index, item in enumerate(value, start=1):
                story.append(Paragraph(f"Record {index}", styles["record"]))
                record = item if isinstance(item, Mapping) else {"value": item}
                story.append(_record_table(record, styles))
        else:
            story.append(_record_table({"value": value}, styles))

    def footer(canvas, doc) -> None:
        canvas.saveState()
        canvas.setStrokeColor(_LINE)
        canvas.line(20 * mm, 16 * mm, A4[0] - 20 * mm, 16 * mm)
        page = Paragraph(f"Inroad customer data export · Page {doc.page}", styles["footer"])
        page.wrapOn(canvas, A4[0] - 40 * mm, 8 * mm)
        page.drawOn(canvas, 20 * mm, 8 * mm)
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
