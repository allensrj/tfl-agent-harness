"""Generation guidance and static checks for the leading clinical program record."""
import os
import re
from datetime import date

_FIELDS = ("Program Name", "Author", "Create Date", "Program Purpose")
AUTHOR_SOURCE_URL = "https://github.com/allensrj/tfl-agent-harness"
_NOTES = {
    "Input Datasets & Filtering": "Name ADaM inputs, population and record conditions, and join keys.",
    "Column Grouping & Denominators": "Identify treatment variables, arm levels, Overall derivation and header N source.",
    "Row Variables & Definitions": "Identify category, parameter and visit variables and define the statistics.",
    "Formatting & Output": "Document ironclad TFL rounding and the display XPT and PDF exports.",
}
_SECTION = re.compile(r"^(Implementation Notes|Methodology|Approach|Program Logic|Design Notes)\s*:?$", re.I)
_PLACEHOLDER = re.compile(r"<[a-z_][^<>\n]*?>|\b(?:TODO|TBD|xxxx-xx-xx|Reference Template)\b", re.I)


def resolve_author_model(host_context=None) -> str | None:
    candidates = [(host_context or {}).get("model")]
    candidates.extend(os.getenv(key) for key in (
        "TFL_MODEL",
        "OPENAI_MODEL",
        "CODEX_MODEL",
        "ANTHROPIC_MODEL",
        "CLAUDE_MODEL",
        "DEEPSEEK_MODEL",
        "KIMI_MODEL_NAME",
        "GEMINI_MODEL",
        "OPENCODE_MODEL",
        "CODEBUDDY_MODEL",
        "WORKBUDDY_MODEL",
        "CURSOR_MODEL",
        "COPILOT_MODEL",
    ))
    for value in candidates:
        if isinstance(value, str) and _valid_model(value.strip()):
            return value.strip()
    return None


def _valid_model(value):
    return bool(value.isascii() and value.isprintable() and re.search(r"[a-zA-Z0-9]", value)
            and not _PLACEHOLDER.search(value)
            and not re.search(r"\bunknown\b|(?:your |current )?model name|tfl-agent-harness", value, re.I))


def program_header_contract(task_id, language, *, title="", population="", host_context=None) -> dict:
    is_r = language.lower() == "r"
    name = f"{task_id}.{'R' if is_r else 'sas'}"
    model = resolve_author_model(host_context)
    author = f"{model or '<Current Model Name>'} ({AUTHOR_SOURCE_URL})"
    created = date.today().isoformat()
    raw_title = (title or task_id).strip().rstrip(".")
    pop_text = (population or "").strip()
    if pop_text and pop_text.casefold() not in raw_title.casefold():
        purpose = f"Generate {raw_title} ({pop_text})."
    else:
        purpose = f"Generate {raw_title}."
    lines = [f"{field:<15} : {value}" for field, value in zip(_FIELDS, (name, author, created, purpose))]
    lines += ["-" * 76, "Implementation Notes:"]
    for index, (heading, guidance) in enumerate(_NOTES.items(), 1):
        lines.extend([f"  {index}. {heading}:", f"     - <{guidance}>"])
    marker = "# " if is_r else "* "
    border = "# " + "=" * 76 if is_r else "/" + "*" * 77
    template = "\n".join([border, *(marker + line for line in lines), border if is_r else "*" * 77 + "/"])
    return {"program_name": name, "author": author, "create_date": created, "program_purpose": purpose,
            "required_fields": list(_FIELDS), "required_notes": dict(_NOTES), "template": template,
            "instruction": "Start the program with this English ASCII comment. Translate the purpose if needed. "
                           "Fill every note from the approved analysis. When no model is supplied, enter your "
                           f"own active model name followed by ({AUTHOR_SOURCE_URL})."}


def extract_leading_header_comment(code, language) -> str | None:
    source = code.removeprefix("\ufeff").lstrip(" \t\r\n")
    if language.lower() == "sas":
        block = re.match(r"/\*.*?\*/", source, re.S)
        return block[0] if block else None
    if source.startswith("#!"):
        source = source.partition("\n")[2].lstrip(" \t\r\n")
    lines = []
    for line in source.splitlines():
        if not line.lstrip().startswith("#"):
            break
        lines.append(line)
        if len(lines) > 1 and line.strip() == lines[0].strip() and re.fullmatch(r"#\s*[=\-]{3,}", line.strip()):
            break
    return "\n".join(lines) or None


def validate_program_header(code, language, *, task_id=None, expected_model=None) -> list[dict]:
    issues = []

    def fail(message):
        issues.append({"severity": "error", "category": "program_header", "line": 1, "message": message,
                       "suggestion": "Complete the English ASCII program_header in the task contract."})

    header = extract_leading_header_comment(code, language)
    if header is None:
        fail("Missing leading program header comment.")
        return issues
    if not header.isascii():
        fail("Program header must contain ASCII characters only.")
    if _PLACEHOLDER.search(header):
        fail("Replace placeholders in the program header.")
    lines = [re.sub(r"^\s*(?:/\*+|\*+/|[#*])\s*", "", line).strip() for line in header.splitlines()]
    fields = {}
    section = len(lines)
    for i, line in enumerate(lines):
        if _SECTION.fullmatch(line):
            section = i
            break
        field = re.fullmatch(r"(Program Name|Author|Create Date|Program Purpose)\s*:\s*(.*)", line, re.I)
        if field:
            fields[field[1].lower()] = field[2]
        elif "program purpose" in fields and re.search(r"[a-z]", line, re.I):
            fields["program purpose"] += " " + line
    ext = ".R" if language.lower() == "r" else ".sas"
    if not re.fullmatch(r"[\w.-]+" + re.escape(ext), fields.get("program name", ""), re.ASCII):
        fail("Program Name must be the task filename with the correct extension.")
    elif task_id is not None and fields["program name"] != f"{task_id}{ext}":
        fail(f"Program Name must match task {task_id}.")
    author = re.fullmatch(rf"(.+?)\s+\({re.escape(AUTHOR_SOURCE_URL)}\)", fields.get("author", ""))
    if not author or not _valid_model(author[1].strip()):
        fail(f"Author must identify the active model followed by ({AUTHOR_SOURCE_URL}).")
    elif expected_model and author[1].strip() != expected_model:
        fail(f"Model mismatch. Use Author: {expected_model} ({AUTHOR_SOURCE_URL}).")
    created = fields.get("create date", "")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", created):
            raise ValueError
        date.fromisoformat(created)
    except ValueError:
        fail("Create Date must be a valid YYYY-MM-DD date.")
    purpose = fields.get("program purpose", "").strip()
    if len(purpose) < 8 or not re.search(r"[A-Za-z]{2,}", purpose):
        fail("Program Purpose must describe the output and population.")
    headings = {heading.casefold(): heading for heading in _NOTES}
    sections = {}
    details = []
    current = None
    for line in lines[section+1:]:
        heading = re.sub(r"^\d+[.)]\s*", "", line).rstrip(":").casefold()
        if heading in headings:
            current = headings[heading]
            sections[current] = []
        elif re.search(r"[a-z]{2}", line, re.I) and not line.endswith(":"):
            details.append(line)
            if current:
                sections[current].append(line)
    if len(details) < 3:
        fail("Implementation Notes must include at least three methodology detail lines.")
    notes = " ".join(details)
    for topic, pattern in [
        ("Input Datasets & Filtering", r"\b(?:ad[a-z0-9]{2,}|datasets?|inputs?|filter\w*|population|subset|where|merge|join|\w+fl)\b"),
        ("Column Grouping & Denominators", r"\b(?:group\w*|classif\w*|arms?|trt\w*|overall|denominators?|treatment|column\w*|header)\b"),
        ("Row Variables & Definitions", r"\b(?:rows?|variables?|categor\w*|param\w*|visit\w*|statistics?|mean|median|summar\w*|incidence|freq\w*|sex|age|soc|pt|endpoint\w*)\b"),
    ]:
        if topic in sections:
            if not sections[topic]:
                fail(f"Implementation Notes must document {topic}.")
        elif not re.search(pattern, notes, re.I):
            fail(f"Implementation Notes must document {topic}.")
    return issues
