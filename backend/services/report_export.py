"""PDF (ReportLab, Hindi shaped with HarfBuzz) and Excel (openpyxl) export of a report."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

FONT_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
_registered = False


def _fonts() -> tuple[str, str]:
    """Hind (Indian Type Foundry, SIL OFL) covers Latin and Devanagari in one face, so mixed
    lines like "सबसे व्यस्त General Medicine" render correctly; HarfBuzz shapes the conjuncts."""
    global _registered
    if not _registered:
        pdfmetrics.registerFont(TTFont("Hind", str(FONT_DIR / "Hind-Regular.ttf"), shapable=True))
        pdfmetrics.registerFont(TTFont("HindBold", str(FONT_DIR / "Hind-SemiBold.ttf"), shapable=True))
        _registered = True
    return "Hind", "HindBold"


def _mixed(text: str, bold: bool = False) -> str:
    """Escape text for Paragraph markup (one font covers both scripts; emoji have no glyph)."""
    return escape(text.replace("⚠️", "⚠").replace("⚠", "ALERT:"))


def _v(v: Any) -> str:
    return "—" if v is None else str(v)


def _sections(c: dict[str, Any]) -> list[tuple[str, list[str], list[list[Any]]]]:
    return [
        ("Census and bed occupancy", ["Ward", "Beds", "Occupied", "Free", "Occupancy %", "Admissions", "Discharges"],
         [[r["ward"], r["beds"], r["occupied"], r["free"], r["occupancy_pct"], r["admissions"], r["discharges"]]
          for r in c["census"]["rows"]]),
        ("OPD footfall by department", ["Department", "Visits", "Seen", "Not seen", "Median wait (min)"],
         [[r["department"], r["visits"], r["seen"], r["not_seen"], r["median_wait_minutes"]] for r in c["opd"]["rows"]]),
        ("Average waits", ["Measure", "Patients", "Mean (min)", "Median (min)"],
         [[label, c["waits"][k]["n"], c["waits"][k]["mean"], c["waits"][k]["median"]] for k, label in (
             ("opd_wait", "OPD token to doctor"), ("ed_door_to_doctor", "ED arrival to doctor"),
             ("ed_to_bed", "ED admission decision to bed"), ("discharge_order_to_departure", "Discharge order to departure"))]),
        ("Disease surveillance (IDSP/IHIP-style draft)", ["Syndrome", "Form", "Today", "Avg previous 7 days", "Flag"],
         [[r["label"], r["form"], r["count"], r["avg_previous_7_days"], "possible cluster" if r["key"] in c["surveillance"]["flags"] else ""]
          for r in c["surveillance"]["rows"]]),
        ("Quality indicators (NABH-style)", ["Indicator", "Value", "Unit", "Definition"],
         [[q["indicator"], q["value"], q["unit"], q["definition"]] for q in c["quality"]]),
        ("Incident log", ["Time", "Category", "Severity", "Location", "Summary"],
         [[r["reported_at"][11:16], r["category"], r["severity"], r["location"], r["summary"]] for r in c["incidents"]["rows"]]),
    ]


def to_pdf(report: dict[str, Any]) -> bytes:
    regular, bold = _fonts()
    c = report["content"]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm, title=f"Daily operations report {c['day']}")
    h1 = ParagraphStyle("h1", fontName=bold, fontSize=15, leading=20, shaping=1)
    h2 = ParagraphStyle("h2", fontName=bold, fontSize=11, leading=15, spaceBefore=8, spaceAfter=4, shaping=1)
    body = ParagraphStyle("b", fontName=regular, fontSize=9, leading=13, shaping=1)
    small = ParagraphStyle("s", fontName=regular, fontSize=7.5, leading=10, textColor=colors.grey, shaping=1)
    cell = ParagraphStyle("c", fontName=regular, fontSize=7.5, leading=9.5, shaping=1)
    status = report["status"] + (f" · {report['submission_ref']} (mock submission)" if report.get("submission_ref") else "")
    story = [Paragraph(_mixed(f"{c['hospital']}: daily operations report, {c['day']}"), h1),
             Paragraph(_mixed(f"Status: {status} · generated {c['generated_at'][:16].replace('T', ' ')} UTC · synthetic data"), small),
             Spacer(1, 6), Paragraph("Executive summary", h2)]
    summary = c["executive_summary"]
    story += [Paragraph(_mixed("• " + b), body) for b in summary["en"]]
    story += [Spacer(1, 4), Paragraph(_mixed("कार्यकारी सारांश", bold=True), h2)]
    story += [Paragraph(_mixed("• " + b), body) for b in summary["hi"]]
    story.append(Paragraph(_mixed(f"Summary written by: {summary['source']}; every number comes from the tables below."), small))
    for title, head, rows in _sections(c):
        story.append(Paragraph(_mixed(title), h2))
        if not rows:
            story.append(Paragraph("No records.", body))
            continue
        data = [[Paragraph(_mixed(h, bold=True), ParagraphStyle("hc", parent=cell, fontName=bold)) for h in head]]
        data += [[Paragraph(_mixed(_v(x)), cell) for x in r] for r in rows]
        t = Table(data, repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6f2f1")),
                               ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5d4")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story.append(t)
    story += [Spacer(1, 6), Paragraph(_mixed(c["surveillance"]["note"]), small), Paragraph(_mixed(c["quality_note"]), small)]
    doc.build(story)
    return buf.getvalue()


def to_xlsx(report: dict[str, Any]) -> bytes:
    c = report["content"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append([f"{c['hospital']}: daily operations report {c['day']}"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([f"Status: {report['status']}" + (f" · {report['submission_ref']} (mock)" if report.get("submission_ref") else "")])
    ws.append([])
    ws.append(["Executive summary (English)"])
    for b in c["executive_summary"]["en"]:
        ws.append(["• " + b])
    ws.append([])
    ws.append(["कार्यकारी सारांश (हिंदी)"])
    for b in c["executive_summary"]["hi"]:
        ws.append(["• " + b])
    ws.column_dimensions["A"].width = 120
    for title, head, rows in _sections(c):
        sheet = wb.create_sheet(title[:31].replace("/", "-"))
        sheet.append(head)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="E6F2F1")
        for r in rows:
            sheet.append(r)
        for i, _ in enumerate(head):
            sheet.column_dimensions[chr(65 + i)].width = 60 if head[i] in ("Definition", "Summary") else 22
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
