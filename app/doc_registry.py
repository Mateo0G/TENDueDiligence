"""Document registry (2.1): one row per unique data-room document with the
fields later stages reason about, all derived in Python from the stored
fact cards and the supersession pass -- no model call.

    doc_type, title, doc_date (ISO when parseable), added_date (upload),
    execution_status in {executed, partially_signed, unsigned, draft, form,
    superseded, not_applicable, unknown}, family_key, canonical, authority.

`authority` ranks how much a document's statement of a fact counts when
documents disagree (see `authority`); the fact ledger resolves conflicts
by authority first, then date.
"""
import datetime as dt
import re

from app import evidence

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(text: str | None) -> str:
    """ISO date from the common ways documents write one; "" if none.
    Month-only dates resolve to the first of the month, years alone to
    January 1 (enough for ordering)."""
    if not text:
        return ""
    t = str(text).strip()
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if m:
        return _iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b", t)
    if m:
        y = int(m.group(3))
        return _iso(y + 2000 if y < 100 else y, int(m.group(1)), int(m.group(2)))
    m = re.search(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", t)
    if m and m.group(1)[:3].lower() in _MONTHS:
        return _iso(int(m.group(3)), _MONTHS[m.group(1)[:3].lower()], int(m.group(2)))
    m = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})", t)
    if m and m.group(2)[:3].lower() in _MONTHS:
        return _iso(int(m.group(3)), _MONTHS[m.group(2)[:3].lower()], int(m.group(1)))
    m = re.search(r"\b([A-Za-z]{3,9})\.?,?\s+(\d{4})", t)
    if m and m.group(1)[:3].lower() in _MONTHS:
        return _iso(int(m.group(2)), _MONTHS[m.group(1)[:3].lower()], 1)
    m = re.search(r"\b(19|20)(\d{2})\b", t)
    if m:
        return _iso(int(m.group(0)), 1, 1)
    return ""


def _iso(y: int, mo: int, d: int) -> str:
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return ""


_LEGACY_STATUS = {"executed": "executed", "unsigned_or_draft": "unsigned", "not_applicable": "not_applicable"}


def execution_status(d: dict) -> str:
    if d.get("superseded_by"):
        return "superseded"
    state = d.get("instrument_state")
    if state and state != "unclear":
        return state
    return _LEGACY_STATUS.get(d.get("execution_status", ""), "unknown")


# Authority of a document as a source for a fact, highest first. Matched on
# type, title and path; the first matching tier wins.
_TIERS = [
    (6, re.compile(r"secretary of state|certif(ied|icate of) (copy|good standing|incorporation|amendment|filing)|"
                   r"uspto|patent office|notice of recordation|filing receipt|official filing|sec filing|form d\b|"
                   r"510\(k\) (clearance|decision)|clearance letter|agency decision", re.I)),
    (5, re.compile(r"audit|counsel|legal opinion|opinion letter|attorney|law firm|response to|company response|"
                   r"board (consent|resolution)|written consent|minutes|stockholder consent|certificate of "
                   r"incorporation|charter|bylaws|securities ledger|cap(italization)? table|bank statement|"
                   r"notice of award|award letter|grant agreement", re.I)),
    (4, re.compile(r"agreement|note\b|warrant|safe\b|term sheet|offer letter|contract|purchase order|license|"
                   r"letter of intent|loi\b|financial statements?|balance sheet|income statement|409a|valuation|"
                   r"test report|validation|study report|submission|pre-sub|q-sub|meeting minutes", re.I)),
    (3, re.compile(r"financial model|forecast|projection|budget|plan|schedule|tracker|summary|memo|report|"
                   r"update|sop|protocol", re.I)),
    (2, re.compile(r"pitch|deck|presentation|overview|one.pager|executive summary|brochure|marketing|website", re.I)),
]


def authority(d: dict, path: str = "") -> int:
    """6 government-certified or official filings; 5 counsel, audits,
    board/stockholder actions, ledgers, bank statements, award notices,
    company responses; 4 executed agreements and formal reports; 3 company
    management documents (models, plans, trackers); 2 pitch and marketing
    material; 1 anything else. Unsigned, draft and form copies drop to at
    most 2, superseded versions to 1."""
    hay = " ".join([d.get("document_type") or "", d.get("title") or "", path])
    rank = next((r for r, rx in _TIERS if rx.search(hay)), 1)
    status = execution_status(d)
    if status == "superseded":
        return 1
    if status in ("unsigned", "draft", "form"):
        return min(rank, 2)
    return rank


def build(job_id) -> list[dict]:
    files, _ = evidence.unique_files(job_id)
    out = []
    for f in files:
        d = f.get("digest") or {}
        path = f.get("source_path") or f["original_filename"]
        created = f.get("created_at")
        out.append({
            "file_id": str(f["id"]),
            "path": path,
            "doc_type": d.get("document_type", ""),
            "title": d.get("title", ""),
            "doc_date": parse_date(d.get("document_date")),
            "added_date": created.date().isoformat() if hasattr(created, "date") else str(created or "")[:10],
            "execution_status": execution_status(d) if d else "unknown",
            "family_key": d.get("family", ""),
            "canonical": not d.get("superseded_by"),
            "superseded_by": d.get("superseded_by", ""),
            "authority": authority(d, path) if d else 1,
            "tags": d.get("tags") or [],
        })
    return out
