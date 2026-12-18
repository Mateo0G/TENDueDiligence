"""Update mode (house style): re-running a job after new documents arrive.

When Stage 2 is restarted and documents were uploaded after the current
report was drafted, the current report's sections are kept on the job as
`previous_version`, with the new files. The new draft then:
- opens its executive summary with an "**Update.**" paragraph naming the
  new documents and what they change (only in this mode);
- lists the new documents in the drafting context;
- highlights in yellow, in the Word file, each paragraph, list item or
  table row that states a figure the previous version did not have
  anywhere, or that names one of the new documents. A section that did
  not exist before is highlighted whole. Rewording alone is not
  highlighted: every redraft rewords.

A restart with no new documents keeps an existing previous version (the
new documents are still new relative to it); `update=false` clears it.
"""
import re

from app import repo

_PAGE_REF = re.compile(r"\((?:p|pp|page|pages)\.?\s*[\d\s,\-–]+\)", re.I)
_FIGURE = re.compile(r"\$?\d[\d,]*(?:\.\d+)?\s*(?:%|[kKmMbB]\b|million|billion)?")
_STEM_JUNK = re.compile(r"[_\-.()\[\]]+")


def snapshot(job_id, force: bool = False) -> dict | None:
    """The current report as the previous version, if any document was
    uploaded after it was drafted (or `force`); else None."""
    sections = repo.list_report_sections(job_id)
    if not sections:
        return None
    drafted = min(s["created_at"] for s in sections)
    new = [f for f in repo.list_dataroom_files(job_id)
           if f.get("created_at") and f["created_at"] > drafted]
    if not new and not force:
        return None
    return {
        "drafted_at": drafted.isoformat(),
        "new_files": [{"path": f.get("source_path") or f["original_filename"],
                       "title": (f.get("digest") or {}).get("title") or "",
                       "added": f["created_at"].isoformat()} for f in new],
        "sections": [{"section_key": s["section_key"], "title": s["title"], "content": s["content"]}
                     for s in sections],
    }


def active(job: dict | None) -> bool:
    return bool((job or {}).get("previous_version"))


def render_new_files(job: dict | None) -> str:
    prev = (job or {}).get("previous_version") or {}
    files = prev.get("new_files") or []
    if not files:
        return ""
    return "\n".join(
        [f"### Documents added since the previous version of this report (drafted {prev['drafted_at'][:10]})",
         "This report is an update. Reflect each of these where relevant and say what it changes."]
        + [f"- {f['path']}" + (f" -- {f['title']}" if f.get("title") else "") + f" (added {f['added'][:10]})"
           for f in files])


def _figures(text: str) -> set[str]:
    text = _PAGE_REF.sub(" ", text or "")
    out = set()
    for m in _FIGURE.finditer(text):
        f = re.sub(r"[\s,$]", "", m.group(0)).lower()
        if len(re.sub(r"\D", "", f)) >= 2:  # single digits (counts, list numbers) are noise
            out.add(f)
    return out


def _doc_names(new_files: list[dict]) -> list[str]:
    """Lowercase names a paragraph could use for a new document: its title
    and its file name without extension or separators."""
    names = set()
    for f in new_files:
        if f.get("title") and len(f["title"]) >= 8:
            names.add(f["title"].lower())
        stem = f["path"].rsplit("/", 1)[-1].rsplit(".", 1)[0]
        stem = _STEM_JUNK.sub(" ", stem).strip().lower()
        if len(stem) >= 8:
            names.add(" ".join(stem.split()))
    return sorted(names)


def _texts(block: dict) -> list[str]:
    t = block.get("type")
    if t in ("paragraph", "callout", "note"):
        return [block.get("text") or ""]
    if t == "bullets":
        return list(block.get("items") or [])
    if t == "table":
        return [" | ".join(r) for r in block.get("rows") or []]
    return []


def _changed(text: str, old_figures: set[str], names: list[str]) -> bool:
    if _figures(text) - old_figures:
        return True
    low = " ".join(_STEM_JUNK.sub(" ", text.lower()).split())
    return any(n in low for n in names)


def mark_changes(sections: list[dict], previous: dict | None) -> list[dict]:
    """Copies of `sections` with highlight marks (see app/docx_builder.py)
    on what is new relative to `previous`."""
    if not previous:
        return sections
    prev_sections = previous.get("sections") or []
    known = {s["section_key"] for s in prev_sections}
    # Figures anywhere in the previous report: a redraft that moves a figure
    # between sections, or cites one the old section left out, is not news
    # (on a redraft with no new documents, the per-section rule lit 28%
    # of paragraphs and rows; the whole-report rule 8.6%).
    old_figures = set().union(*[_figures(t) for s in prev_sections for b in s["content"] for t in _texts(b)]
                              or [set()])
    names = _doc_names(previous.get("new_files") or [])
    out = []
    for s in sections:
        figures = old_figures if s["section_key"] in known else None
        blocks = []
        for b in s.get("content") or []:
            b = dict(b)
            t = b.get("type")
            if t in ("paragraph", "callout", "note"):
                b["highlight"] = figures is None or _changed(b.get("text") or "", figures, names)
            elif t == "bullets":
                b["highlight_items"] = [i for i, x in enumerate(b.get("items") or [])
                                        if figures is None or _changed(x, figures, names)]
            elif t == "table":
                b["highlight_rows"] = [i for i, r in enumerate(b.get("rows") or [])
                                       if figures is None or _changed(" | ".join(r), figures, names)]
            blocks.append(b)
        out.append({**s, "content": blocks})
    return out
