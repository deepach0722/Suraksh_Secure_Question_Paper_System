from pathlib import Path
import re
import fitz
from pptx import Presentation
from .formatter import parse_question

QUESTION_START = re.compile(r"(?im)^\s*(?:question\s*)?(?:q\s*)?(\d{1,3})\s*[\).:-]\s+")

def extract_pptx(path: str) -> str:
    prs = Presentation(path)
    pages = []
    for slide_no, slide in enumerate(prs.slides, 1):
        texts = []
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                texts.append(shape.text.strip())
        if texts:
            pages.append(f"[SLIDE {slide_no}]\n" + "\n".join(texts))
    return "\n\n".join(pages)

def extract_pdf(path: str) -> str:
    doc = fitz.open(path)
    pages = []
    for page_no, page in enumerate(doc, 1):
        text = page.get_text("text").strip()
        if text:
            pages.append(f"[PAGE {page_no}]\n{text}")
    return "\n\n".join(pages)

def extract_document(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext == ".pptx":
        return extract_pptx(path)
    if ext == ".pdf":
        return extract_pdf(path)
    raise ValueError("Only PPTX and PDF files are supported.")

def extract_questions(path: str):
    raw = extract_document(path)
    matches = list(QUESTION_START.finditer(raw))
    questions = []
    for i, match in enumerate(matches):
        start = match.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
        block = raw[start:end].strip()
        block = re.sub(r"\[(?:PAGE|SLIDE)\s+\d+\]\s*", "", block, flags=re.I).strip()
        if len(block) >= 8:
            questions.append({
                "id": f"Q{len(questions)+1:03d}",
                "source_number": int(match.group(1)),
                "text": block,
                "formatted": parse_question(block),
            })
    return raw, questions
