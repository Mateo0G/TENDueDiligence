"""Fact ledger and issue tracker (2.2).

Ledger: every fact card's `ledger_facts` (subject, attribute, value, as-of,
quote) grouped by normalized subject + attribute. Within a group the value
from the most authoritative source wins (doc_registry.authority), then the
latest as-of / document date. Disagreeing values are kept as
`superseded`; when the top sources tie on authority and date but disagree,
the group is `unresolved` and the writers are told to state both.

Issue tracker: every `open_items` entry a document raises is matched
against what later documents provide or resolve. Python shortlists a few
candidate answers per issue (shared subject words and figures, answer not
dated before the question); one cheap-model call per batch picks the one
that actually answers it. A document that answers questions it quotes
(e.g. a response letter) can resolve its own items. Status: open / in_progress / resolved, with the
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


_PAGE_REF = re.compile(r"\s*\((?:pp?\.|page|sheet:?|tab:?)[^)]*\)", re.I)
# Flow metrics belong to a period: FY2027 revenue does not supersede FY2026's.
_FLOW = re.compile(r"revenue|sales|ebitda|net (loss|income)|loss|income|expense|burn|cash flow|units|"
                   r"patients|customers|tests|margin|cost", re.I)


def clean_value(v: str) -> str:
    """The value without page / sheet references ("$5 (p. 3)" -> "$5")."""
    return _PAGE_REF.sub("", v or "").strip()


def _period(attr: str, as_of: str, value: str) -> str:
    if not _FLOW.search(attr or ""):
        return ""
    m = re.search(r"(?<!\d)(?:19|20)\d\d(?!\d)", f"{as_of} {attr} {value}")
    return m.group(0) if m else ""


def _base(path: str) -> str:
    return (path or "").replace("\\", "/").rsplit("/", 1)[-1]


def _value_key(v: str) -> str:
    """Values compare by their numbers when they have any (so "$1.2M" and
    "$1,200,000" agree), else by normalized text."""
    nums = []
    for m in re.finditer(r"(\d[\d,]*\.?\d*)\s*(k|thousand|m|million|mm|b|billion|%)?\b", clean_value(v).lower()):
        try:
            n = float(m.group(1).replace(",", "").rstrip("."))
        except ValueError:
            continue
        n *= {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "mm": 1e6, "b": 1e9, "billion": 1e9}.get(
            m.group(2) or "", 1)
        nums.append(round(n, 4))
    return "#" + ",".join(f"{n:g}" for n in nums) if nums else " ".join(_words(clean_value(v)))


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
            as_of = doc_registry.parse_date(x.get("as_of")) or reg["doc_date"]
            rows.append({
                "subject": x.get("subject") or "", "attribute": x["attribute"], "value": clean_value(x["value"]),
                "as_of": as_of, "quote": x.get("quote") or "", "path": reg["path"], "authority": reg["authority"],
                "tags": reg["tags"],
                "key": (subject_key(x.get("subject"), own), attribute_key(x["attribute"]),
                        _period(x["attribute"], x.get("as_of") or "", x["value"])),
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


_ISSUE_STOP = {
    "about", "also", "been", "being", "company", "confirm", "confirmed", "confirmation", "could", "diligence",
    "document", "documents", "does", "from", "have", "into", "item", "items", "missing", "need", "needed",
    "needs", "obtain", "please", "provide", "provided", "request", "requested", "required", "requires",
    "review", "should", "that", "their", "there", "these", "this", "those", "under", "were", "what", "when",
    "which", "will", "with", "would", "explain", "clarify", "clarified", "pending", "outstanding", "status",
    "update", "updated", "response", "responses", "answer", "answered",
}
CANDIDATES = 4
ISSUE_BATCH = 30


def _terms(text: str, drop: frozenset = frozenset()) -> set[str]:
    """Subject words (6-letter stems, so 'reconcile' meets 'reconciliation')
    and figures (digits only, years left out) of an issue or answer. The
    trailing "(who raised it / page)" note and the company's own name are
    not subject words."""
    low = re.sub(r"\([^()]*\)\s*$", "", (text or "").lower())
    out = {w[:6] for w in re.findall(r"[a-z][a-z\-]{3,}", low) if w not in _ISSUE_STOP and w[:6] not in drop}
    out |= {d for d in (re.sub(r"\D", "", n) for n in re.findall(r"\d[\d,.]*\d", low))
            if not re.fullmatch(r"(19|20)\d\d", d)}
    return {t for t in out if len(t) >= 3}


def issue_candidates(raised: list[dict], answers: list[dict], k: int = CANDIDATES,
                     company_name: str = "") -> list[list[int]]:
    """For each raised item, up to `k` answer indexes that share its subject
    words (weighted by rarity across the answers) and are not dated before
    it. Two shared words, or one shared figure, are needed."""
    import math
    from collections import Counter

    drop = frozenset(w[:6] for w in re.findall(r"[a-z]{4,}", _LEGAL.sub(" ", company_name.lower())))
    a_terms = [_terms(a["item"], drop) for a in answers]
    df = Counter(t for ts in a_terms for t in ts)
    n = len(answers)
    out = []
    for r in raised:
        rt = _terms(r["item"], drop)
        scored = []
        for j, a in enumerate(answers):
            if a is r or a["item"] == r["item"]:
                continue
            if r["date"] and a["date"] and a["date"] < r["date"]:
                continue
            if a["status"] != "resolved" and a["source"] == r["source"]:
                continue  # a sibling open item in the same document, not an answer
            shared = rt & a_terms[j]
            if len(shared) < 2 and not any(t.isdigit() for t in shared):
                continue
            score = sum(math.log((n + 1) / (df[t] + 0.5)) for t in shared)
            scored.append((score, a["date"] or "", j))
        scored.sort(reverse=True)
        out.append([j for _, _, j in scored[:k]])
    return out


def track_issues(company_name: str, raised: list[dict], answers: list[dict]) -> list[dict]:
    """Match raised items to answers: Python shortlists candidates (shared
    subject words, answer not dated before the question), then one cheap
    model call per batch picks the candidate that actually answers it."""
    from app import claude_client

    if not raised:
        return []
    raised = raised[:200]
    answers = answers[:400]
    cands = issue_candidates(raised, answers, company_name=company_name)
    asks = [(n, f"{r['date'] or 'undated'} | {r['source']} | {r['raised_by']} | {r['item']}",
             [f"{answers[j]['date'] or 'undated'} | {answers[j]['source']} | {answers[j]['status']} | "
              f"{answers[j]['item']}" for j in cs])
            for n, (r, cs) in enumerate(zip(raised, cands), 1) if cs]
    picked: dict[int, int] = {}
    for i in range(0, len(asks), ISSUE_BATCH):
        for m in claude_client.match_open_items(company_name, asks[i:i + ISSUE_BATCH]):
            letter = (m.answer or "").strip().lower()[:1]
            cs = cands[m.issue - 1] if 1 <= m.issue <= len(raised) else []
            if letter and 0 <= ord(letter) - 97 < len(cs):
                picked[m.issue] = cs[ord(letter) - 97]
    out = []
    for n, r in enumerate(raised, 1):
        a = answers[picked[n]] if n in picked else None
        if a and r["date"] and a["date"] and a["date"] < r["date"]:
            a = None  # an answer can't predate the question
        status = (("resolved" if a["status"] == "resolved" else "in_progress") if a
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


def render(ledger: dict | None, max_facts: int = 60, max_issues: int = 40) -> str:
    """The prefix block: facts where documents DISAGREE (resolved, and ties)
    and the open / resolved issues. Single-source and agreeing facts are
    already in the evidence pack."""
    if not ledger or not (ledger.get("facts") or ledger.get("issues")):
        return ""
    lines = []
    multi = [f for f in ledger.get("facts") or [] if f["status"] in ("resolved", "unresolved")]
    multi.sort(key=lambda f: (-f["authority"], {"resolved": 0, "unresolved": 1}[f["status"]]))
    if multi:
        lines += ["### Fact ledger: values where documents disagree",
                  "Resolved in code: the most authoritative source wins (official filings, then counsel, audits, "
                  "board actions, ledgers and bank statements, then executed agreements, then management documents, "
                  "then pitch material), then the latest date. Use the current value; mention an older one only "
                  "where the change matters. \"Sources disagree\" items: check which applies before using either."]
        for f in multi[:max_facts]:
            head = f"{f['subject']} -- {f['attribute']}: {f['value']}" + (f" (as of {f['as_of']})" if f["as_of"] else "")
            old = "; ".join(f"{s['value']} ({_base(s['source'])})" for s in f["superseded"][:2])
            if f["status"] == "unresolved":
                lines.append(f"- Sources disagree: {head} [{_base(f['source'])}] vs {old}")
            else:
                lines.append(f"- {head} [per {_base(f['source'])}]" + (f"; superseded: {old}" if old else ""))
    issues = ledger.get("issues") or []
    if issues:
        order = {"resolved": 0, "in_progress": 1, "open": 2}
        issues = sorted(issues, key=lambda i: order.get(i["status"], 3))[:max_issues]
        lines += ["", "### Issue tracker: questions and open items raised in the documents",
                  "An item is open only if no later document answers it. For resolved items describe the current "
                  "position, not the earlier question."]
        for i in issues:
            res = (f" -> {i['status'].replace('_', ' ')} by {_base(i['resolved_by'])}"
                   + (f" ({i['resolution_date']})" if i["resolution_date"] else "")) if i["resolved_by"] else ""
            lines.append(f"- [{i['status'].replace('_', ' ')}] {i['item'][:220]} ({_base(i['source'])}"
                         + (f", {i['date']}" if i["date"] else "") + f"){res}")
    return "\n".join(lines)
