"""Per-coach setup checklist as a PDF, from the same files the kit runs on.

    python -m kit.checklist --coach config/coach.example.yaml --out docs/setup-checklist.pdf
"""

from __future__ import annotations

import argparse
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .audit import BY_HAND, FIELDS
from .config import load_coach
from .core import TAKEOVER_TAG, Coach
from .flows import Flows, Step

INK, SOFT, LINE = colors.HexColor("#1d2a26"), colors.HexColor("#5b6a64"), colors.HexColor("#c9d3ce")
BODY = ParagraphStyle("b", fontName="Helvetica", fontSize=11, leading=15, textColor=INK)
SMALL = ParagraphStyle("s", parent=BODY, fontSize=11, textColor=SOFT)
H1 = ParagraphStyle("h1", parent=BODY, fontName="Helvetica-Bold", fontSize=21, leading=26)
H2 = ParagraphStyle("h2", parent=BODY, fontName="Helvetica-Bold", fontSize=13, leading=18, spaceBefore=14, spaceAfter=5)


def timing(s: Step) -> str:
    d, word = (s.after, "after entering") if s.before is None else (s.before, "before the call")
    minutes = int(d.total_seconds() // 60)
    if not minutes:
        return "right away"
    n, unit = (minutes // 1440, "day") if minutes % 1440 == 0 and minutes > 1440 else (minutes // 60, "hour") if minutes % 60 == 0 else (minutes, "minute")
    return f"{n} {unit}{'' if n == 1 else 's'} {word}"


def build(coach: Coach, flows: Flows, out: str, audit: list[dict] | None = None) -> None:
    def rows(items: list[tuple[str, bool | None, str]]) -> Table:
        t = Table([["", Paragraph(escape(w) + (f"<br/><font color='#a13321'>{escape(fix)}</font>" if fix else ""), BODY)] for w, _, fix in items],
                  colWidths=[0.34 * inch, 6.4 * inch])
        style = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]
        t.setStyle(TableStyle(style))
        marks = [ok for _, ok, _ in items]
        draw = t.drawOn

        def with_boxes(canvas, x, y, _sW=0):
            draw(canvas, x, y, _sW)
            top = y + sum(t._rowHeights)
            for h, ok in zip(t._rowHeights, marks):
                canvas.setStrokeColor(INK)
                canvas.setLineWidth(1)
                canvas.rect(x + 5, top - 18, 10, 10)
                if ok:
                    canvas.setLineWidth(1.8)
                    canvas.lines([(x + 7, top - 13, x + 9.5, top - 16), (x + 9.5, top - 16, x + 14.5, top - 8.5)])
                top -= h
        t.drawOn = with_boxes
        return t

    story: list = [Paragraph(f"Setup checklist: {escape(coach.coach)}", H1), Spacer(1, 4),
                   Paragraph(f"Timezone {escape(coach.timezone)}. Sender {escape(coach.sender_number or 'not chosen yet')}. "
                             + ("Ticked items were checked in the account by the audit." if audit else "Tick each item once it is done."), SMALL)]
    planned = [
        ("Account", f"Timezone is {coach.timezone}"), ("Calendar", f"Calendar \"{coach.calendar}\" exists and is active"),
        *[("Workflows", f"\"{w.name}\" exists once and is published") for w in flows.workflows.values()],
        *[("Contact fields", f"Field {f} exists") for f in FIELDS], ("Contact fields", f"Tag {TAKEOVER_TAG} exists"),
        ("Pipeline", f"Pipeline \"{coach.pipeline}\" has the stages {', '.join(coach.stages)}"),
        *[("Permissions", f"Rep {r['name']} is a user in this account") for r in coach.reps]]
    items = [(r["area"], r["what"], r["ok"], r["fix"]) for r in audit] if audit else [(a, w, None, "") for a, w in planned]
    items += [(a, w, None, "") for a, w in BY_HAND]
    for area in dict.fromkeys(i[0] for i in items):
        block = [(w, ok, fix) for a, w, ok, fix in items if a == area]
        story.append(KeepTogether([Paragraph(area, H2), rows(block)]))
    story.append(Paragraph("Texts this setup sends", H2))
    for w in flows.workflows.values():
        t = Table([[Paragraph(timing(s), SMALL), Paragraph(escape(s.text), BODY)] for s in w.steps], colWidths=[1.75 * inch, 4.99 * inch])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE), ("LEFTPADDING", (0, 0), (0, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
        story.append(KeepTogether([Spacer(1, 6), Paragraph(f"<b>{escape(w.name)}</b>", BODY), t]))

    def footer(canvas, doc):
        canvas.setFont("Helvetica", 9)
        canvas.setFillColor(SOFT)
        canvas.drawString(0.88 * inch, 0.5 * inch, coach.coach)
        canvas.drawRightString(LETTER[0] - 0.88 * inch, 0.5 * inch, f"Page {doc.page}")

    SimpleDocTemplate(out, pagesize=LETTER, leftMargin=0.88 * inch, rightMargin=0.88 * inch, topMargin=0.8 * inch, bottomMargin=0.85 * inch,
                      title=f"Setup checklist: {coach.coach}", author=coach.coach).build(story, onFirstPage=footer, onLaterPages=footer)


def main() -> None:
    ap = argparse.ArgumentParser(description="Write the setup checklist PDF")
    ap.add_argument("--coach")
    ap.add_argument("--out", default="docs/setup-checklist.pdf")
    a = ap.parse_args()
    build(load_coach(a.coach), Flows.load(), a.out)
    print(f"Wrote {a.out}")


if __name__ == "__main__":
    main()
