"""Load a report (.docx or .md) into ordered text units with their
Heading 1 / Heading 2, so the scorer can pick a section's text, the
Executive Summary paragraph for it, and passages elsewhere."""
import pathlib
import re
from dataclasses import dataclass

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@dataclass
class Unit:
    h1: str
    h2: str
    text: str
    kind: str  # "para" | "row"


def _norm_heading(h: str, company: str | None) -> str:
    h = " ".join(h.split())
    if company:
        h = re.sub(rf"^{re.escape(company)}\s*[:\-–—|]?\s*", "", h, flags=re.I)
    return h


def load_docx(path: str, company: str | None = None) -> list[Unit]:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(path)
    units, h1, h2 = [], "", ""
    for el in d.element.body.iterchildren():
        if el.tag == f"{W}p":
            p = Paragraph(el, d)
            text = p.text.strip()
            if not text:
                continue
            style = p.style.name if p.style is not None else ""
            if style == "Heading 1":
                h1, h2 = _norm_heading(text, company), ""
                continue
            if style == "Heading 2":
                h2 = _norm_heading(text, company)
                continue
            units.append(Unit(h1, h2, text, "para"))
        elif el.tag == f"{W}tbl":
            t = Table(el, d)
            for r in t.rows:
                cells, seen = [], set()
                for c in r.cells:
                    if id(c._tc) in seen:
                        continue
                    seen.add(id(c._tc))
                    cells.append(" ".join(c.text.split()))
                row = " | ".join(cells).strip(" |")
                if row:
                    units.append(Unit(h1, h2, row, "row"))
    return units


def load_md(path: str, company: str | None = None) -> list[Unit]:
    units, h1, h2 = [], "", ""
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("# "):
            h1, h2 = _norm_heading(s[2:], company), ""
        elif s.startswith("## "):
            h2 = _norm_heading(s[3:], company)
        elif s.startswith("|"):
            if not re.fullmatch(r"[|\s:\-]+", s):
                units.append(Unit(h1, h2, s.strip(" |"), "row"))
        else:
            units.append(Unit(h1, h2, s.lstrip("-* "), "para"))
    return units


def load(path: str, company: str | None = None) -> list[Unit]:
    return load_md(path, company) if path.lower().endswith((".md", ".markdown")) else load_docx(path, company)


def full_text(units: list[Unit]) -> str:
    return "\n".join(u.text for u in units)
