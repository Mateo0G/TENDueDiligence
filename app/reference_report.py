"""Reference material for Stage 2 drafting and the docx's front matter.

- reference/style_skeleton.json (built by scripts/build_style_skeleton.py
  from a client-approved report): the LAYOUT of each report subsection --
  callout boxes, paragraph counts, tables with their generic column
  headers, sub-headings, bullet lists -- and its length. No sentences,
  figures or names from the reference report reach a prompt.
- reference/AccuBreath_Due_Diligence_Report.docx: source of the standing
  TEN Capital Network disclaimer boilerplate.
"""
import functools
import json

from docx import Document as DocxDocument

REFERENCE_DOCX_PATH = "reference/AccuBreath_Due_Diligence_Report.docx"
STYLE_SKELETON_PATH = "reference/style_skeleton.json"


@functools.lru_cache(maxsize=1)
def _skeleton() -> dict[str, dict[str, dict]]:
    try:
        with open(STYLE_SKELETON_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _compact(layout: list[str]) -> list[str]:
    """Merge runs of identical items ("callout box" x6 -> "6 callout boxes")."""
    out: list[list] = []
    for item in layout:
        if out and out[-1][0] == item:
            out[-1][1] += 1
        else:
            out.append([item, 1])
    res = []
    for item, n in out:
        if n == 1:
            res.append(item)
        elif item.startswith("callout box"):
            res.append(f"{n} callout boxes (1-3 sentences each)")
        else:
            res.append(f"{item} x{n}")
    return res


def style_excerpt(style_h1: str, style_h2s: list[str], drop=None, titles: dict | None = None) -> str:
    """The layout of the given subsections in the Team's reports: structure
    only, one line per block, in order. `drop` (a pattern) removes layout
    lines that belong to an industry this company is not in -- the layout
    reference comes from one company's report (app/industry_modules.py).
    `titles` maps a reference sub-heading to this job's title for it."""
    report = _skeleton().get(style_h1, {})
    parts = []
    for h2 in dict.fromkeys(style_h2s):  # de-dupe, keep order
        sk = report.get(h2)
        if not sk or not sk.get("layout"):
            continue
        layout = [line for line in sk["layout"] if not (drop and drop.search(line))]
        if not layout:
            continue
        label = "the report's opening" if h2 == "_intro" else f'"{(titles or {}).get(h2, h2)}"'
        parts.append(f"- {label}: " + "; ".join(_compact(layout)).replace("{company}", "the company"))
    return "\n".join(parts)


def reference_words(style_h1: str, style_h2: str) -> int | None:
    """Length of this subsection in the Team's reference report, in words
    (tables included). Drafting targets this length band: unbounded drafts
    ran to twice it, and output tokens are the largest cost there is."""
    sk = _skeleton().get(style_h1, {}).get(style_h2)
    return sk["words"] if sk and sk.get("words") else None


@functools.lru_cache(maxsize=1)
def get_disclaimer_text() -> str:
    """The standing "TEN Capital Network Disclaimer" boilerplate from the
    reference report's front matter. This is legal boilerplate that should
    be identical across reports, unlike section content -- reused verbatim
    rather than regenerated per company."""
    doc = DocxDocument(REFERENCE_DOCX_PATH)
    found_label = False
    lines = []
    for p in doc.paragraphs:
        text = p.text.strip()
        if p.style.name == "Heading 1" and text:
            break  # front matter ends at the first real heading
        if found_label:
            if text:
                lines.append(text)
        elif text == "TEN Capital Network Disclaimer:":
            found_label = True
    return "\n\n".join(lines)

