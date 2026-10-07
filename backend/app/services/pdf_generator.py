from pathlib import Path
from xml.sax.saxutils import escape
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
from .formatter import parse_question


def generate_pdf(path, exam_name, questions):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        path,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=20 * mm,
        bottomMargin=20 * mm,
    )
    styles = getSampleStyleSheet()
    title = ParagraphStyle(
        "ExamTitle", parent=styles["Heading1"], alignment=TA_CENTER,
        fontSize=16, leading=20, spaceAfter=22
    )
    qstyle = ParagraphStyle(
        "Question", parent=styles["Normal"], fontSize=11,
        leading=16, spaceAfter=5
    )
    option_style = ParagraphStyle(
        "Option", parent=styles["Normal"], fontSize=10.5,
        leading=15, leftIndent=18, firstLineIndent=-10, spaceAfter=3
    )

    story = [Paragraph(escape(exam_name), title)]
    for number, question in enumerate(questions, 1):
        parsed = parse_question(question)
        story.append(
            Paragraph(
                f"<b>{number}.</b> {escape(parsed['question'])}",
                qstyle,
            )
        )
        for option in parsed["options"]:
            story.append(
                Paragraph(
                    f"<b>{escape(option['label'])}.</b> {escape(option['text'])}",
                    option_style,
                )
            )
        story.append(Spacer(1, 9))

    doc.build(story)
