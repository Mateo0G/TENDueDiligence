"""Fix E: check every "missing document" claim before the draft is compiled.

The drafts said the executed IRA, the warrants, offer letters and more were
"not in the data room" when they were. After drafting, this:

1. finds every sentence claiming something is missing, unsigned,
   unconfirmed or not provided (table cells and list items included);
2. matches each against the fact card of every document in the room
   (BM25 over title, type, parties and summary -- local, free);
3. asks the reading model, in ONE batched call, whether any candidate
   document actually contradicts the claim;
4. rewrites only the overturned passages, in ONE drafting-model call, with
   the contradicting documents' facts attached, and patches them in place;
5. logs every claim checked and every one overturned (storage JSON,
   GET /jobs/{id}/absence-log).
"""
import json
import re

from app import evidence, repo, storage

ABSENCE = re.compile(
    r"not (?:in|included in|present in|provided in|found in|located in|available in|on file in) the data ?room|"
    r"not (?:been )?(?:provided|included|located|found|seen|produced|documented|filed|recorded|countersigned)|"
    r"\bmissing\b|\babsent\b|\bundated\b|\bundocumented\b|\bunsigned\b|\bnot on file\b|\bno record of\b|"
    r"could not (?:be )?(?:confirm|verif|locat|review)|\bunconfirmed\b|\bunverified\b|"
    r"\bno (?:executed|signed|countersigned|dated|copy of|filed)\b|does not contain|were not reviewed|"
    r"not (?:yet )?(?:executed|signed|dated)|\bnot found\b|no evidence of|(?:only|just) (?:a|the) (?:form|template|draft)\b|"
    r"lacks? (?:a |any )?(?:signature|date|countersignature)|pending (?:execution|signature)|"
    r"signature (?:block |line |page )?(?:is |was |left )?blank|blank signature|"
    r"not (?:be |been |clearly |fully |properly )+(?:executed|signed)|(?:copy|version|counterpart) (?:is |was )?unsigned",
    re.I,
)
MAX_CLAIMS = 200
CLAIMS_PER_CALL = 15   # x up to 4 candidates: ~25k tokens a call, far below Haiku 5.5's 100k price tier
CANDIDATES_PER_CLAIM = 3   # per search (card metadata, full text)
MAX_CANDIDATES = 4
SNIPPET = 500
# Documents that answer or confirm things: responses, counsel, official records.
_ANSWERING = re.compile(r"response|counsel|attorney|legal opinion|certif|filing receipt|recordation|"
                        r"secretary of state|uspto|board (consent|resolution)|written consent|minutes", re.I)


def log_key(job_id) -> str:
    return f"reports/{job_id}/absence_check.json"


def _units(sections: list[dict]):
    """Every text unit of the report: (section_key, path, text). path
    locates it inside the section's blocks for patching."""
    for s in sections:
        for bi, b in enumerate(s["content"]):
            t = b.get("type")
            if t in ("paragraph", "callout", "note"):
                yield s["section_key"], (bi, "text"), b.get("text") or ""
            elif t == "bullets":
                for ii, item in enumerate(b.get("items") or []):
                    yield s["section_key"], (bi, "items", ii), item
            elif t == "table":
                for ri, row in enumerate(b.get("rows") or []):
                    # a table row is checked as one unit (claims like "IRA | Not found | ...")
                    yield s["section_key"], (bi, "rows", ri), " | ".join(row)


def _sentences(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"(?<=[.;!?])\s+", text) if x.strip()]


def find_claims(sections: list[dict]) -> list[dict]:
    claims = []
    for key, path, text in _units(sections):
        for sent in _sentences(text):
            if ABSENCE.search(sent):
                claims.append({"id": f"c{len(claims)}", "section_key": key, "path": list(path), "unit": text,
                               "claim": sent[:500]})
                if len(claims) >= MAX_CLAIMS:
                    return claims
    return claims


def _card_text(f: dict, snippet: str = "") -> str:
    from app import doc_registry
    d = f.get("digest") or {}
    facts = "; ".join((k["fact"] if isinstance(k, dict) else str(k)) for k in (d.get("key_facts") or [])[:10])
    fam = f" | family: {d['family']}" + (f", superseded by {d['superseded_by']}" if d.get("superseded_by") else
                                         ", current version") if d.get("family") else ""
    return (f"[{f.get('source_path') or f['original_filename']}] {d.get('document_type', '')} | "
            f"{d.get('document_date') or 'undated'} | {doc_registry.execution_status(d)}{fam} | "
            f"signed by: {'; '.join(d.get('signatories') or []) or '-'}\n{d.get('summary', '')}\n{facts}"
            + (f"\nMatching text: \"{snippet}\"" if snippet else ""))


def _snippet(text: str, query_tokens: list[str]) -> str:
    """The SNIPPET-sized window of `text` around the rarest query token it
    contains (the longest, as a cheap proxy)."""
    low = text.lower()
    for tok in sorted(set(query_tokens), key=len, reverse=True):
        i = low.find(tok)
        if i >= 0:
            a = max(0, i - SNIPPET // 3)
            return " ".join(text[a:a + SNIPPET].split())
    return " ".join(text[:SNIPPET].split())


def candidates(job_id, claims: list[dict]) -> tuple[dict[str, list[str]], list[dict]]:
    """claim id -> candidate documents (fact card + matching text), and the
    search log. Four searches per claim: BM25 over card metadata; BM25 over
    the full page text; the current / executed member of any matched
    document's family; the best-matching response, counsel letter, consent
    or official record."""
    from rank_bm25 import BM25Okapi

    files, _ = evidence.unique_files(job_id)
    files = [f for f in files if (f.get("digest") or {}) and not (f["digest"].get("fallback"))]
    if not files:
        return {}, []
    by_path = {(f.get("source_path") or f["original_filename"]): f for f in files}
    docs = [f"{f.get('source_path') or ''} {f['original_filename']} {(f['digest'] or {}).get('document_type', '')} "
            f"{(f['digest'] or {}).get('title', '')} {' '.join((f['digest'] or {}).get('parties') or [])} "
            f"{(f['digest'] or {}).get('summary', '')}" for f in files]
    bm25 = BM25Okapi([evidence._tokens(d) or ["_"] for d in docs])
    try:
        text_bm25, chunks = evidence._page_index(job_id)
    except Exception:
        text_bm25, chunks = None, []
    family_current = {}
    for f in files:
        d = f["digest"]
        if d.get("family") and not d.get("superseded_by"):
            family_current.setdefault(d["family"], f)
    answering = [i for i, f in enumerate(files)
                 if _ANSWERING.search(f"{f['digest'].get('document_type', '')} {f['digest'].get('title', '')} "
                                      f"{f.get('source_path') or f['original_filename']}")]
    out, log = {}, []
    for c in claims:
        q = evidence._tokens(c["claim"])
        picked: dict[str, str] = {}   # path -> snippet
        entry = {"id": c["id"], "claim": c["claim"], "query": " ".join(q)}
        scores = bm25.get_scores(q)
        meta = [i for i in sorted(range(len(files)), key=lambda i: -scores[i])[:CANDIDATES_PER_CLAIM] if scores[i] > 1.0]
        entry["metadata_hits"] = [[files[i].get("source_path") or files[i]["original_filename"],
                                   round(float(scores[i]), 2)] for i in meta]
        for i in meta:
            picked.setdefault(files[i].get("source_path") or files[i]["original_filename"], "")
        entry["text_hits"] = []
        if text_bm25 is not None and q:
            ts = text_bm25.get_scores(q)
            seen = set()
            for k in sorted(range(len(chunks)), key=lambda k: -ts[k])[:30]:
                if ts[k] <= 2.0 or len(seen) >= CANDIDATES_PER_CLAIM:
                    break
                path = chunks[k]["path"]
                if path in seen or path not in by_path:
                    continue
                seen.add(path)
                entry["text_hits"].append([path, chunks[k]["page"], round(float(ts[k]), 2)])
                if not picked.get(path):
                    picked[path] = _snippet(chunks[k]["text"], q)
        added = []
        for path in list(picked):
            fam = by_path[path]["digest"].get("family")
            cur = family_current.get(fam) if fam else None
            if cur is not None:
                cp = cur.get("source_path") or cur["original_filename"]
                if cp not in picked:
                    picked[cp] = ""
                    added.append(cp)
        entry["family_added"] = added
        if answering:
            best = max(answering, key=lambda i: scores[i])
            bp = files[best].get("source_path") or files[best]["original_filename"]
            if scores[best] > 1.0 and bp not in picked:
                picked[bp] = ""
                entry["answering_added"] = bp
        if picked:
            out[c["id"]] = [_card_text(by_path[p], snip) for p, snip in list(picked.items())[:MAX_CANDIDATES]]
        entry["candidates"] = list(picked)[:MAX_CANDIDATES]
        log.append(entry)
    return out, log


def _patch(blocks: list[dict], path: list, new_text: str) -> None:
    bi, kind = path[0], path[1]
    if kind == "text":
        blocks[bi]["text"] = new_text
    elif kind == "items":
        blocks[bi]["items"][path[2]] = new_text
    elif kind == "rows":
        row = blocks[bi]["rows"][path[2]]
        cells = [c.strip() for c in new_text.split("|")]
        if len(cells) == len(row):
            blocks[bi]["rows"][path[2]] = cells


def _safe_rewrite(company_name: str, units: list) -> dict:
    from app import claude_client
    out = {}
    for i in range(0, len(units), 15):
        try:
            out.update(claude_client.rewrite_absence_units(company_name, units[i:i + 15]))
        except Exception as exc:
            import logging
            logging.getLogger("absence").warning("absence rewrite batch failed: %s", exc)
    return out


def run(job_id, company_name: str) -> dict:
    from app import claude_client

    sections = repo.list_report_sections(job_id)
    claims = find_claims(sections)
    cands, searches = candidates(job_id, claims) if claims else ({}, [])
    checked = [c for c in claims if c["id"] in cands]
    verdicts = {}
    batch_errors = []
    for i in range(0, len(checked), CLAIMS_PER_CALL):
        try:
            verdicts.update(claude_client.verify_absence_claims(company_name, [
                (c["id"], c["claim"], cands[c["id"]]) for c in checked[i:i + CLAIMS_PER_CALL]]))
        except Exception as exc:  # one bad batch must not lose the others
            batch_errors.append(f"{type(exc).__name__}: {str(exc)[:300]}")
    overturned = [c for c in checked if verdicts.get(c["id"], {}).get("overturned")]

    # Rewrite each affected unit once, with all of its overturned claims.
    by_unit: dict[tuple, dict] = {}
    for c in overturned:
        u = by_unit.setdefault((c["section_key"], tuple(c["path"])), {"unit": c["unit"], "corrections": []})
        u["corrections"].append(f"{c['claim']} -> {verdicts[c['id']]['correction']} "
                                f"(document: {verdicts[c['id']]['document']})")
    rewrites = _safe_rewrite(company_name, [
        (f"u{n}", u["unit"], u["corrections"], " | " in u["unit"] and k[1][1] == "rows")
        for n, (k, u) in enumerate(by_unit.items())]) if by_unit else {}
    patched = 0
    rows = {s["section_key"]: s for s in sections}
    for n, (key, u) in enumerate(by_unit.items()):
        new = rewrites.get(f"u{n}")
        if not new:
            continue
        section_key, path = key
        s = rows[section_key]
        _patch(s["content"], list(path), new)
        repo.upsert_report_section(job_id, section_key, s["title"], s["order_index"], s["content"],
                                   s.get("source_task_id"), heading_level=s.get("heading_level") or 1,
                                   meta=s.get("meta") or {})
        patched += 1
    log = {"claims_found": len(claims), "claims_checked": len(checked), "overturned": [
        {**c, "verdict": verdicts[c["id"]]} for c in overturned], "units_rewritten": patched,
        "stood": [{"claim": c["claim"], "section_key": c["section_key"]} for c in checked if c not in overturned],
        "no_candidates": [{"claim": c["claim"], "section_key": c["section_key"]} for c in claims if c["id"] not in cands],
        "batch_errors": batch_errors,
        "searches": searches}
    storage.put_bytes(log_key(job_id), json.dumps(log, indent=1).encode("utf-8"), content_type="application/json")
    return {"claims_found": len(claims), "checked": len(checked), "overturned": len(overturned),
            "units_rewritten": patched}
