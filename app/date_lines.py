"""Blank date lines: documents whose own date was left blank.

Organizational documents are often signed with the date line still blank
("September [__], 2021", "Adopted ________ 2021"). The reading model then
took a date from the file name ("... (9.17.21) Signed.pdf") or turned a
bare year into January 1, and the report stated an adoption date the
document does not bear -- missing the ratification point an investor
needs. This checks each document's opening text once (deterministic, no
model call) and records the blank line in its digest; the evidence pack
then flags any date shown for it as not the document's own.
"""
import logging
import re

from app import repo

log = logging.getLogger("date_lines")

HEAD_CHARS = 3_000
_MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
_BLANK = re.compile(
    rf"\b{_MONTH}\s*(?:\[\s*_*\s*\]|_{{2,}})\s*,?\s*(?:19|20)\d{{2}}"          # September [__], 2021 / September ___, 2021
    r"|\b(?:dated|adopted|effective|made|entered into)(?:\s+(?:as of|on))?\s*:?\s*(?:\[\s*_*\s*\]|_{3,})"  # Adopted ______
    r"|\[\s*date\s*\]",                                                      # [DATE]
    re.I)


def blank_date_line(text: str) -> str:
    """The blank date line in a document's opening text, or ""."""
    m = _BLANK.search((text or "")[:HEAD_CHARS])
    return " ".join(m.group(0).split()) if m else ""


def shown_date(d: dict) -> str:
    """The date to show for a digest, flagged when the document's own date
    line is blank (any date then comes from elsewhere, e.g. the file name)."""
    date = d.get("document_date") or ""
    if d.get("date_line_blank"):
        line = d["date_line_blank"]
        return (f"{date} -- not the document's own date: its date line is blank (\"{line}\")" if date
                else f"undated (its date line is blank: \"{line}\")")
    return date or "undated"


def mark(job_id) -> int:
    """Record `date_line_blank` in every read digest not yet checked.
    Returns how many documents have a blank date line."""
    from app import evidence

    blank = 0
    for f in repo.list_dataroom_files(job_id):
        d = f.get("digest") or {}
        if not d or d.get("fallback"):
            continue
        if "date_line_blank" not in d:
            line = blank_date_line(evidence.file_text(f))
            repo.set_file_digest(str(f["id"]), {**d, "date_line_blank": line})
            d = {**d, "date_line_blank": line}
        blank += bool(d.get("date_line_blank"))
    return blank
