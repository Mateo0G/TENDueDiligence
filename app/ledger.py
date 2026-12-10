"""Fact ledger and issue tracker (2.2).

Ledger: every fact card's `ledger_facts` (subject, attribute, value, as-of,
quote) grouped by normalized subject + attribute. Within a group the value
from the most authoritative source wins (doc_registry.authority), then the
latest as-of / document date. Disagreeing values are kept as
`superseded`; when the top sources tie on authority and date but disagree,
the group is `unresolved` and the writers are told to state both.

Issue tracker: every `open_items` entry a document raises is matched
against what later documents provide or resolve -- one reading-model call
(cheap tier) proposes matches, Python checks the dates (a resolution must
not predate the question). Status: open / in_progress / resolved, with the
resolving document.

Only groups with two or more sources (where resolution matters) and the
issues go into the drafting prefix; single-source facts are already in the
evidence pack.
"""
import logging
import re

from app import doc_registry, repo

log = logging.getLogger("ledger")

_STOP = {"the", "a", "an", "of", "total", "current", "number", "amount", "company's", "s", "as", "per", "in",
         "on", "to", "for"}
_LEGAL = re.compile(r"\b(inc|llc|l\.l\.c|corp|corporation|ltd|limited|co|company|plc|lp|l\.p)\b\.?", re.I)


def _words(s: str) -> list[str]:
    return [w for w in re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).split() if w not in _STOP]


def subject_key(subject: str, own_names: set[str]) -> str:
    s = _LEGAL.sub(" ", (subject or "").lower())
    words = _words(s)
    if not words or " ".join(words) in own_names or words == ["company"] or set(words) <= own_names:
        return "company"
    return " ".join(words)


def attribute_key(attr: str) -> str:
    return " ".join(sorted(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
                           for w in _words(attr)))


def _value_key(v: str) -> str:
    """Values compare by their numbers when they have any (so "$1.2M" and
    "$1,200,000" agree), else by normalized text."""
    nums = []
    for m in re.finditer(r"(\d[\d,]*\.?\d*)\s*(k|thousand|m|million|mm|b|billion|%)?\b", (v or "").lower()):
        try:
            n = float(m.group(1).replace(",", "").rstrip("."))
        except ValueError:
            continue
        n *= {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "mm": 1e6, "b": 1e9, "billion": 1e9}.get(
            m.group(2) or "", 1)
        nums.append(round(n, 4))
    return "#" + ",".join(f"{n:g}" for n in nums) if nums else " ".join(_words(v))


def _own_names(names: list[str]) -> set[str]:
    out = set()
    for n in names:
        w = _words(_LEGAL.sub(" ", (n or "").lower()))
        if w:
            out.add(" ".join(w))
            out.update(w)
    return out


def collect(files: list[dict], registry: dict[str, dict], own: set[str]) -> list[dict]:
    rows = []
    for f in files:
        d = f.get("digest") or {}
        reg = registry.get(str(f["id"]))
        if not reg:
            continue
        for x in d.get("ledger_facts") or []:
            if not (x.get("attribute") and x.get("value")):
                continue
            rows.append({
                "subject": x.get("subject") or "", "attribute": x["attribute"], "value": x["value"],
                "as_of": doc_registry.parse_date(x.get("as_of")) or reg["doc_date"],
                "quote": x.get("quote") or "", "path": reg["path"], "authority": reg["authority"],
                "tags": reg["tags"], "key": (subject_key(x.get("subject"), own), attribute_key(x["attribute"])),
            })
    return rows


def resolve(rows: list[dict]) -> list[dict]:
    """Group rows by key and pick the winner of each group."""
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault(r["key"], []).append(r)
    out = []
    for key, rs in groups.items():
        rs.sort(key=lambda r: (r["authority"], r["as_of"] or ""), reverse=True)
        win = rs[0]
        wkey = _value_key(win["value"])
        others = [r for r in rs[1:] if _value_key(r["value"]) != wkey]
        same = [r for r in rs[1:] if _value_key(r["value"]) == wkey]
        tie = [r for r in others if r["authority"] == win["authority"] and (r["as_of"] or "") == (win["as_of"] or "")]
        out.append({
            "subject": win["subject"] or key[0], "attribute": win["attribute"], "value": win["value"],
            "as_of": win["as_of"], "source": win["path"], "quote": win["quote"], "authority": win["authority"],
            "tags": sorted({t for r in rs for t in r["tags"]}),
            "status": "unresolved" if tie else ("resolved" if others else "agreed"),
            "confirmed_by": sorted({r["path"] for r in same} - {win["path"]}),
            "superseded": [{"value": r["value"], "as_of": r["as_of"], "source": r["path"]} for r in others],
            "n_sources": len({r["path"] for r in rs}),
        })
    return out


def collect_issues(files: list[dict], registry: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """(raised/in-progress items, resolving items), each with source and date."""
    raised, answers = [], []
    for f in files:
        d = f.get("digest") or {}
        reg = registry.get(str(f["id"]))
        if not reg:
            continue
        for x in d.get("open_items") or []:
            item = {"item": x.get("item", ""), "status": x.get("status", "raised"),
                    "raised_by": x.get("raised_by", ""), "source": reg["path"], "date": reg["doc_date"]}
            if not item["item"]:
                continue
            (answers if item["status"] == "resolved" else raised).append(item)
            if item["status"] == "in_progress":
                answers.append(item)
    return raised, answers


def track_issues(company_name: str, raised: list[dict], answers: list[dict]) -> list[dict]:
    """Match raised items to later answers (one cheap-model call), then keep
    only matches whose answer is not dated before the question."""
    from app import claude_client

    if not raised:
        return []
    raised = raised[:150]
    answers = answers[:250]
    matches = claude_client.match_open_items(
        company_name,
        [f"{n} | {r['date'] or 'undated'} | {r['source']} | {r['raised_by']} | {r['item']}" for n, r in enumerate(raised, 1)],
        [f"{n} | {a['date'] or 'undated'} | {a['source']} | {a['status']} | {a['item']}" for n, a in enumerate(answers, 1)],
    ) if answers else []
    by_issue = {m.issue: m for m in matches}
    out = []
    for n, r in enumerate(raised, 1):
        m = by_issue.get(n)
        a = answers[m.answer - 1] if m and 1 <= m.answer <= len(answers) else None
        if a and r["date"] and a["date"] and a["date"] < r["date"]:
            a = None  # an answer can't predate the question
        status = (("resolved" if a["status"] == "resolved" else "in_progress") if a and a["source"] != r["source"]
                  else r["status"] if r["status"] == "in_progress" else "open")
        out.append({**r, "status": status, "resolved_by": a["source"] if a else "",
                    "resolution": a["item"] if a else "", "resolution_date": a["date"] if a else ""})
    return out


def build(job_id, company_name: str, own_names: list[str]) -> dict:
    files = repo.list_dataroom_files(job_id)
    reg = {r["file_id"]: r for r in doc_registry.build(job_id)}
    own = _own_names([company_name, *own_names])
    facts = resolve(collect(files, reg, own))
    raised, answers = collect_issues(files, reg)
    try:
        issues = track_issues(company_name, raised, answers)
    except Exception as exc:
        log.warning("issue tracking failed: %s", exc)
        issues = [{**r, "status": "open" if r["status"] != "in_progress" else "in_progress", "resolved_by": "",
                   "resolution": "", "resolution_date": ""} for r in raised]
    return {
        "facts": facts, "issues": issues,
        "counts": {"facts": len(facts), "multi_source": sum(f["n_sources"] > 1 for f in facts),
                   "resolved_conflicts": sum(f["status"] == "resolved" for f in facts),
                   "unresolved": sum(f["status"] == "unresolved" for f in facts),
                   "issues": len(issues), "issues_resolved": sum(i["status"] == "resolved" for i in issues)},
    }


def render(ledger: dict | None, max_facts: int = 160, max_issues: int = 100) -> str:
    if not ledger or not (ledger.get("facts") or ledger.get("issues")):
        return ""
    lines = []
    multi = [f for f in ledger.get("facts") or [] if f["n_sources"] > 1 or f["status"] != "agreed"]
    multi.sort(key=lambda f: ({"unresolved": 0, "resolved": 1}.get(f["status"], 2), -f["authority"]))
    if multi:
        lines += ["### Fact ledger: values stated by more than one document",
                  "Resolved in code: the most authoritative source wins (official filings and certified copies, "
                  "then counsel, audits, board actions, ledgers and bank statements, then executed agreements and "
                  "formal reports, then management documents, then pitch material), then the latest date. Use the "
                  "current value; mention an older one only where the change matters. For UNRESOLVED items state "
                  "both values with their sources."]
        for f in multi[:max_facts]:
            head = f"{f['subject']} -- {f['attribute']}: {f['value']}" + (f" (as of {f['as_of']})" if f["as_of"] else "")
            src = f"per {f['source']}" + (f"; also {', '.join(f['confirmed_by'][:3])}" if f["confirmed_by"] else "")
            old = "; ".join(f"{s['value']} ({s['source']}{', ' + s['as_of'] if s['as_of'] else ''})"
                            for s in f["superseded"][:3])
            tag = "UNRESOLVED: " if f["status"] == "unresolved" else ""
            lines.append(f"- {tag}{head} [{src}]" + (f". Other values: {old}" if old else ""))
    issues = ledger.get("issues") or []
    if issues:
        issues = sorted(issues, key=lambda i: {"open": 0, "in_progress": 1, "resolved": 2}.get(i["status"], 3))
        lines += ["", "### Issue tracker: questions and open items raised in the documents",
                  "An item is open only if no later document answers it. For resolved items describe the current "
                  "position, not the earlier question."]
        for i in issues[:max_issues]:
            raised = f"raised{' by ' + i['raised_by'] if i['raised_by'] else ''} in {i['source']}" + \
                     (f" ({i['date']})" if i["date"] else "")
            res = (f" -- {i['status'].replace('_', ' ')} by {i['resolved_by']}"
                   + (f" ({i['resolution_date']})" if i["resolution_date"] else "") + f": {i['resolution']}"
                   ) if i["resolved_by"] else ""
            lines.append(f"- [{i['status'].replace('_', ' ')}] {i['item']} ({raised}){res}")
    return "\n".join(lines)
