import re

OPTION_MARKER = re.compile(r"(?:^|\s)(?:\(?([A-Da-d])\)?[.)\-:]|([A-Da-d])[.)\-:])\s+")
QUESTION_NUMBER = re.compile(r"^\s*(?:question\s*)?(?:q\s*)?\d{1,3}\s*[\).:-]\s*", re.I)


def parse_question(text: str):
    """Split an extracted question into question text and MCQ options.

    The original wording is retained; only presentation is separated into
    question text and option lines when A-D markers are detected.
    """
    clean = re.sub(r"\r\n?", "\n", text).strip()
    clean = QUESTION_NUMBER.sub("", clean, count=1).strip()

    # First try line-based option detection. This is the safest case for PPT/PDF.
    lines = [line.strip() for line in clean.split("\n") if line.strip()]
    option_indices = []
    for idx, line in enumerate(lines):
        if re.match(r"^\(?[A-Da-d]\)?[.)\-:]\s+", line):
            option_indices.append(idx)

    if option_indices:
        first = option_indices[0]
        question_part = " ".join(lines[:first]).strip()
        options = []
        for pos, idx in enumerate(option_indices):
            end = option_indices[pos + 1] if pos + 1 < len(option_indices) else len(lines)
            block = " ".join(lines[idx:end]).strip()
            marker = re.match(r"^\(?([A-Da-d])\)?[.)\-:]\s+(.*)$", block, re.S)
            if marker:
                options.append({"label": marker.group(1).upper(), "text": marker.group(2).strip()})
        if question_part and options:
            return {"question": question_part, "options": options}

    # Handle inline formats such as: Question? A) ... B) ... C) ... D) ...
    matches = list(re.finditer(r"(?:^|\s)\(?([A-Da-d])\)?[.)\-:]\s+", clean))
    if len(matches) >= 2:
        first = matches[0]
        question_part = clean[:first.start()].strip()
        options = []
        for i, match in enumerate(matches):
            start = match.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(clean)
            option_text = clean[start:end].strip()
            if option_text:
                options.append({"label": match.group(1).upper(), "text": option_text})
        if question_part and options:
            return {"question": question_part, "options": options}

    return {"question": clean, "options": []}
