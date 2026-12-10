"""Builds reference/style_skeleton.json from a finished, client-approved due
diligence report (.docx): the LAYOUT of each subsection, with no content.

Drafting calls are shown how the Team lays a subsection out -- callout box,
how many paragraphs, which tables with which columns, sub-headings,
bullet lists -- and how long it runs. They are never shown the reference
report's sentences, figures or names: the reference is a real company's
approved report, and putting its facts into prompts would leak an answer
key into generation (tests/test_no_answer_key_in_generation.py checks the
output against the evaluation fixtures).

Table column headers and sub-headings are kept only when every word is in
GENERIC_WORDS below (plain due-diligence vocabulary); otherwise the column
becomes "<column>" and the sub-heading "<subheading>". Years become
"<year>", the reference company's own name becomes "{company}".

Usage: python scripts/build_style_skeleton.py "<reference .docx>" "<company name as written in it>"
"""
import json
import re
import sys

import docx
from docx.table import Table
from docx.text.paragraph import Paragraph

OUT_PATH = "reference/style_skeleton.json"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

GENERIC_WORDS = set("""
# % $ a about acquirer acquiring action advantage affiliation agreement amount an analog and application applied
appetite assessment assumed assumption at background base basis best board budget business buyer by can cap case
cash category class close comment company comparable compared compensation competitor component concentration
contribution conversion convertible could counterparty country cover coverage current data date dates deficiency
departure detail detailed diligence dimension discount document due driver element employees enabled engagement
equity estimated event evidence examples exit expected experience exploit figure finding findings fit for former
founder from fully gap group has holder holdings how impact implication implications implied in inflection instrument
interests investor investors irr is issue it item items key level life likelihood likely management market matters
measure metric milestone mitigation model moic month months name national need needed net new no. notable note notes
noted observation observations of on only opportunities option or organization outcome outstanding over overall
overview ownership patients per period phase planned point population position post-money potential pre-money price
principal priority probability profiled program proves provision quantitative rating rationale recent recommended
relationship relevance remedy reported request requested requirement result return revenue risk risks role room
round salary sample scenario segment series service setting severity share shares shows since size source stage
start states status step-up still strategic strength strengths stronger study summary target team term terms that
the threat threats time timeframe timing title to trend trends type used valuation value view weakness weaknesses
what where who why with workstream diluted thousands accrual milestones regulatory life-cycle path plan timeline
review conclusion conclusions profile profiles customer customers letters pricing reimbursement forecast economics
derived metrics effect returns technical how technology works development performance requirements versus context
readiness supply chain map suppliers advisors advisory consultants clinical members organization chart planned hires
hire corporate snapshot ip head-to-head scorecard which advantages are demonstrated verification omitted content
affects analysis questions answer answers sources statements income expenses operating flow balance sheet
capitalization table cap table use uses funds sufficiency competitive landscape comparison exits paths proposed
recommendations product products manufacturing quality system design freeze officers directors observers
below zero claimed differentiator follow-up defensibility warrant warrants measure they judgment patient relative
agreements tam sam som consulting employment executed finished description government grants report non-disclosure
project intended use risk-weighted separation supplier facility observed details provided should pre-funding
post-funding without engineering financial holders options hires
""".split())

MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"


def _norm_company(text: str, company: str) -> str:
    short = company.split()[0]
    pat = rf"\b(?:{re.escape(company)}|{re.escape(short)})(?:,? Inc\.?)?('s)?"
    return re.sub(pat, lambda m: "{company}" + (m.group(1) or ""), text)


def _generic(text: str, company: str) -> str | None:
    """`text` with years/periods/company normalized, or None if any word is
    outside the generic vocabulary."""
    t = _norm_company(text, company)
    t = re.sub(rf"\b{MONTHS}\s*[–-]\s*{MONTHS}\s*(?:19|20)\d\d\b", "<period>", t, flags=re.I)
    t = re.sub(r"\b(?:FY|Q[1-4]\s*)?(?:19|20)\d\d\b", "<year>", t)
    t = re.sub(r"^\(\$ thousands\)$", "($ thousands)", t)
    words = re.findall(r"[A-Za-z][A-Za-z.\-]*|#|%|\$|\d+", t.replace("{company}", " ").replace("<year>", " ")
                       .replace("<period>", " ").replace("'s", " ").replace("\u2019s", " "))
    for w in words:
        lw = w.lower().strip(".")
        if lw in GENERIC_WORDS or lw + "." in GENERIC_WORDS or (len(lw) == 1 and lw.isalpha()):
            continue
        return None
    return t.strip()


def _layout(lines: list[str], company: str) -> list[str]:
    """Compress a subsection's lines into layout items."""
    out: list[str] = []

    def push(item: str):
        # merge runs: "paragraph" x3 -> "3 paragraphs", "bullet" x4 -> "bulleted list (4 items)"
        if out and item in ("paragraph", "bullet") and out[-1].startswith(item):
            n = int(re.search(r"\((\d+)\)", out[-1]).group(1)) + 1
            out[-1] = f"{item} ({n})"
        elif item in ("paragraph", "bullet"):
            out.append(f"{item} (1)")
        else:
            out.append(item)

    for line in lines:
        if line.startswith("[TABLE]"):
            rows = [r for r in line.split("\n")[1:] if r and r != "[/TABLE]"]
            header = rows[0].split(" | ") if rows else []
            cols = [(_generic(c, company) or "<column>") if c.strip() else "" for c in header]
            push(f"table, {max(len(rows) - 1, 0)} rows: " + " | ".join(cols))
        elif line.startswith("### "):
            text = line[4:]
            m = re.match(r"^(\d+)\.\s", text)
            g = _generic(text, company)
            push("sub-heading: " + (g if g else ("<n>. <item name>" if m else "<subheading>")))
        elif line.startswith("[CALLOUT BOX]"):
            push("callout box (1-3 sentences)")
        elif line.startswith("[SOURCE NOTE]"):
            push("source note")
        elif line.startswith("[LABEL]"):
            g = _generic(line[7:].strip(), company)
            push("label: " + (g or "<label>"))
        elif line.startswith("- "):
            push("bullet")
        elif line.strip():
            push("paragraph")
    return [re.sub(r"^bullet \((\d+)\)$", r"bulleted list (\1 items)", x).replace("paragraph (1)", "1 paragraph")
            .replace("paragraph (", "paragraphs (") for x in out]


def build(path: str, company: str) -> dict:
    sys.path.insert(0, "scripts")
    from build_style_guide import build as build_text  # parses the docx into per-subsection lines

    text = build_text(path)
    out: dict[str, dict] = {}
    for h1, subs in text.items():
        k1 = _norm_company(h1, company)
        for h2, body in subs.items():
            k2 = _norm_company(h2, company)
            lines, buf = [], []
            for line in body.split("\n"):
                if line.startswith("[TABLE]") or buf:
                    buf.append(line)
                    if line == "[/TABLE]":
                        lines.append("\n".join(buf))
                        buf = []
                    continue
                lines.append(line)
            out.setdefault(k1, {})[k2] = {"words": len(body.split()), "layout": _layout(lines, company)}
    return out


if __name__ == "__main__":
    result = build(sys.argv[1], sys.argv[2])
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(f"wrote {OUT_PATH}: {len(result)} reports, {sum(len(s) for s in result.values())} subsections")
