"""Verification pass after drafting, before the .docx is built (P6).

1. Absence check (app/absence.py): "missing / unsigned / unconfirmed"
   claims contradicted by a document in the room.
2. Coverage (Python, no LLM): every required fact -- spreadsheet facts
   (app/structured.py), roster rows (app/rosters.py), competitor-employer
   overlaps -- must appear in its report; numbers and names are normalized.
3. Cross-section consistency (app/consistency.py): atomic claims from
   every factual sentence and from the computed facts / Key Facts, grouped
   and compared in Python; plus a deterministic role check against the
   entity/role register (signers are not board members).
4. Forbidden phrases ("not established", "not populated", tool failures).

Missing facts are added by rewriting the single best-matching paragraph;
inconsistent sentences and forbidden phrases are rewritten in place --
never whole sections -- in small drafting-model batches. Every finding and
correction goes to verification_log.json (GET /jobs/{id}/verification-log).
The rewrites are core verification, not optional work: they run past the
soft limit, and each call is still held to the hard limit (app/usage.py).
Required-metric pre-fills are logged as gaps but never drive a rewrite.
"""
import json
import logging
import re

from app import absence, consistency, evidence, industry_modules, ledger, repo, required_metrics, rosters, storage, usage

log = logging.getLogger("verify")

FORBIDDEN = re.compile(r"not established|not populated|search tool|tool (failed|was unavailable|unavailable)|"
                       r"search (cap|limit)|cap was reached|could not be (searched|researched)", re.I)
CLAIM_HINT = re.compile(r"\d|\b(director|board|observer|chair|advis|investigator|founder|ceo|cfo|officer|consultant|filed|"
                        r"executed|signed|pool|reserved)\b", re.I)
UNITS_PER_REWRITE = 15


def log_key(job_id) -> str:
    return f"reports/{job_id}/verification_log.json"


def _norm(s: str) -> str:
    return re.sub(r"[\s,$]", "", s.lower())


def _report_texts(sections: list[dict]) -> dict[str, str]:
    from app.pipeline import render_blocks_as_text
    out: dict[str, list[str]] = {}
    for s in sections:
        out.setdefault(s["section_key"].split(".", 1)[0], []).append(render_blocks_as_text(s["content"]))
    return {k: "\n".join(v) for k, v in out.items()}


# --------------------------------------------------------------- coverage --

def required_facts(job: dict) -> list[dict]:
    """(report, token that must appear, the fact to state if it doesn't)."""
    req = []
    sf = job.get("structured_facts") or {}
    cap = sf.get("cap_table") or {}
    facts = sf.get("facts") or []

    def fact_with(token: str) -> str:
        return next((f for f in facts if token in f), token)

    if cap.get("fully_diluted"):
        for rep in ("corp_legal", "financial"):
            for v in (cap.get("outstanding"), cap["fully_diluted"]):
                if v:
                    t = f"{v:,.0f}"
                    req.append({"report": rep, "token": t, "fact": fact_with(t)})
    if cap.get("plan_pool"):
        t = f"{cap['plan_pool']:,.0f}"
        req.append({"report": "corp_legal", "token": t, "fact": fact_with(t)})
    for f in facts:
        m = re.search(r"= \$(\d+\.\d{3}) per share", f)
        if m:
            for rep in ("financial", "corp_legal", "executive_summary"):
                req.append({"report": rep, "token": m.group(1), "fact": f})
        m = re.search(r"implies about \$(\d+\.\d{2}) per share", f)
        if m:
            req.append({"report": "financial", "token": m.group(1), "fact": f})
    for sc in sf.get("scenarios") or []:
        rev = next((v for k, v in sc["values"].items() if re.search(r"20\d\d revenue", k, re.I) and
                    re.search(r"2032|203\d", k)), None)
        try:
            token = f"{float(rev) / 1e6:.1f}" if rev is not None else None
        except (TypeError, ValueError):
            token = None
        if token:
            req.append({"report": "financial", "token": token,
                        "fact": next((f for f in facts if sc["scenario"] in f), sc["scenario"])})
    for g in sf.get("grants") or []:
        t = f"{g['amount']:,.0f}"
        req.append({"report": "financial", "token": t, "fact": fact_with(t)})
    r = job.get("rosters") or {}
    for o in r.get("employer_overlaps") or []:
        for rep in ("hr", "competition"):
            req.append({"report": rep, "token": o["person"].split()[-1], "fact":
                        f"{o['person']} previously worked at {o['employer']}, a competitor ({o['competitor']})."})
    for ev in (r.get("ip_events") or [])[:30]:
        num = re.sub(r"[^\d/,]", "", ev.get("number", ""))
        if len(re.sub(r"\D", "", num)) >= 6:
            req.append({"report": "ip", "token": num, "fact":
                        f"{ev.get('number')}: {ev.get('event')} {ev.get('date')}"
                        + (f" (reel/frame {ev['reel_frame']})" if ev.get("reel_frame") else "")})
    kf = job.get("key_facts") or {}
    own = {w for n in (job.get("company_name"), kf.get("legal_name"), kf.get("short_name")) if n
           for w in re.findall(r"[a-z0-9]{3,}", n.lower()) if w not in ("inc", "llc", "corp", "the", "health")}
    for a in (r.get("agreements") or [])[:40]:
        cp = (a.get("counterparty") or "").split(",")[0].strip()
        executed = str(a.get("executed") or "").lower() in ("yes", "true", "executed", "signed")
        plain = len(cp.split()) <= 5 and not re.search(r"[()\d;]", cp)
        if executed and plain and len(cp) > 3 and not any(t in cp.lower() for t in own):
            req.append({"report": "contracts", "token": cp, "fact":
                        f"{a.get('type')} with {a.get('counterparty')} ({a.get('date')}"
                        + (f", fee {a['fee']}" if a.get("fee") else "") + f", executed: {a.get('executed')})"})
    # Required metrics with a ledger-backed figure (config/required_metrics.yaml).
    led = sf.get("ledger")
    # Logged as gaps only: a metric pre-fill is a pattern match over the
    # ledger, too loose to rewrite the report from.
    modules = industry_modules.active(job)
    for rep in required_metrics.reports(modules) + ["executive_summary"]:
        req += [{**i, "log_only": True} for i in required_metrics.check_items(rep, led, modules)]
    return req


_ID_SEP = re.compile(r"(?<=\d)[/,\- .](?=\d)")


def _present(token: str, text: str) -> bool:
    """Filing/award/registration numbers match on their digits whatever the
    separators ("12/345,678" = "12345678"); other tokens as before."""
    digits = re.sub(r"\D", "", token)
    if len(digits) >= 6 and len(digits) >= len(re.sub(r"\s", "", token)) - 4:
        return re.search(rf"(?<!\d){digits}(?!\d)", _ID_SEP.sub("", text)) is not None
    return _norm(token) in _norm(text)


def missing_facts(texts: dict[str, str], req: list[dict]) -> list[dict]:
    out = []
    for r in req:
        text = texts.get(r["report"], "")
        if text and not _present(r["token"], text):
            out.append(r)
    return out


# ----------------------------------------------------------- the pass --

def _units(sections: list[dict]):
    """(section_key, path, text) for every paragraph-level unit."""
    yield from absence._units(sections)


def _best_paragraph(sections: list[dict], report: str, fact: str):
    """The paragraph in `report` sharing the most words with `fact`."""
    words = set(re.findall(r"[a-z]{4,}", fact.lower()))
    best, score = None, -1
    for key, path, text in _units(sections):
        if key.split(".", 1)[0] != report or path[1] != "text" or len(text) < 80:
            continue
        s = len(words & set(re.findall(r"[a-z]{4,}", text.lower())))
        if s > score:
            best, score = (key, tuple(path), text), s
    return best


def fact_store(job: dict) -> str:
    from app import structured
    parts = [evidence.render_key_facts(job.get("key_facts")), structured.render(job.get("structured_facts"))]
    files, _ = evidence.unique_files(job["id"])
    hist = [f"- {(f['digest'] or {}).get('family')}: {(f['digest'] or {}).get('family_history')}"
            for f in files if (f.get("digest") or {}).get("is_current") and (f["digest"] or {}).get("family_history")]
    if hist:
        parts.append("### Current versions of document families\n" + "\n".join(hist))
    reg = rosters.render_register((job.get("rosters") or {}).get("register"))
    people = (job.get("rosters") or {}).get("people") or []
    if reg:
        parts.append(reg)
    elif people:
        parts.append("### People and their roles as the documents state them\n" + "\n".join(
            f"- {p['name']}: {'; '.join(p['roles'])[:240]}" for p in people[:120]))
    return "\n\n".join(p for p in parts if p)


def run(job_id, company_name: str) -> dict:
    from app import claude_client

    errors = []
    try:
        result = {"absence": absence.run(job_id, company_name)}  # rewrites its own corrections
    except Exception as exc:  # each step is independent: log and go on
        log.exception("absence check failed")
        errors.append(f"absence: {type(exc).__name__}: {str(exc)[:400]}")
        result = {"absence": {"error": errors[-1]}}
    job = repo.get_job(job_id)
    sections = repo.list_report_sections(job_id)
    texts = _report_texts(sections)

    # 2. coverage
    req = required_facts(job)
    missing = missing_facts(texts, req)
    # 3. cross-section consistency (2.10): atomic claims from the report and
    # the authoritative lines, grouped and compared in Python.
    store = fact_store(job)
    claims = []
    for key, path, text in _units(sections):
        for s in re.split(r"(?<=[.;!?])\s+", text):
            if CLAIM_HINT.search(s) and len(s) > 30:
                claims.append({"id": f"s{len(claims)}", "section_key": key, "path": list(path), "unit": text,
                               "sentence": s[:400]})
    by_claim = {c["id"]: c for c in claims}
    kf = job.get("key_facts") or {}
    own = ledger._own_names([company_name, job.get("company_name") or "", kf.get("legal_name") or "",
                             kf.get("short_name") or ""])
    try:
        atoms = consistency.extract(company_name, claims, consistency._authority_lines(job))
        cmp = consistency.compare(atoms, by_claim, (job.get("structured_facts") or {}).get("ledger"), own)
    except Exception as exc:
        log.exception("consistency pass failed")
        errors.append(f"consistency: {type(exc).__name__}: {str(exc)[:400]}")
        atoms, cmp = [], {"groups": 0, "conflicts": [], "fixes": []}
    contradictions = [{**by_claim[f["id"]], "correction": f["fix"]} for f in cmp["fixes"]]
    # 3b. role claims against the entity/role register (Python)
    roles = rosters.role_conflicts([(c["id"], c["sentence"]) for c in claims],
                                   (job.get("rosters") or {}).get("register"))
    # 4. forbidden phrases
    phrases = [{"section_key": k, "path": list(p), "unit": t, "issue": FORBIDDEN.search(t).group(0)}
               for k, p, t in _units(sections) if FORBIDDEN.search(t)]

    # One rewrite call for everything that needs changing, unit by unit.
    edits: dict[tuple, dict] = {}
    for c in contradictions:
        e = edits.setdefault((c["section_key"], tuple(c["path"])), {"unit": c["unit"], "fixes": []})
        e["fixes"].append(c["correction"])
    for r in roles:
        c = by_claim[r["id"]]
        e = edits.setdefault((c["section_key"], tuple(c["path"])), {"unit": c["unit"], "fixes": []})
        e["fixes"].append(r["fix"])
    for p in phrases:
        e = edits.setdefault((p["section_key"], tuple(p["path"])), {"unit": p["unit"], "fixes": []})
        e["fixes"].append(f"Remove the wording \"{p['issue']}\": give the best-supported figure from the fact "
                          f"store, marked (unverified) if needed, or a specific follow-up item instead.")
    by_report: dict[str, list[dict]] = {}
    for m in (m for m in missing if not m.get("log_only")):
        by_report.setdefault(m["report"], []).append(m)
    for report, ms in by_report.items():
        target = _best_paragraph(sections, report, " ".join(m["fact"] for m in ms))
        if target:
            e = edits.setdefault((target[0], target[1]), {"unit": target[2], "fixes": []})
            e["fixes"] += [f"Add this fact (exact figures): {m['fact']}" for m in ms[:12]]

    skipped = False  # rewrites are core verification; each call is still held to the hard limit
    patched = 0
    rewrites_done: dict[tuple, bool] = {}
    if edits and not skipped:
        units = [(f"u{n}", e["unit"], e["fixes"], k[1][1] == "rows") for n, (k, e) in enumerate(edits.items())]
        rewrites = {}
        # Small batches: one call for everything hit the 32k output cap.
        for i in range(0, len(units), UNITS_PER_REWRITE):
            try:
                rewrites.update(claude_client.rewrite_absence_units(
                    company_name, units[i:i + UNITS_PER_REWRITE], context=store[:40_000], purpose="verify_rewrite"))
            except Exception as exc:  # incl. the budget guard's refusal: record it, don't hide it
                log.warning("rewrite batch failed: %s", exc)
                errors.append(f"rewrite: {type(exc).__name__}: {str(exc)[:300]}")
        rows = {s["section_key"]: s for s in sections}
        for n, (key, e) in enumerate(edits.items()):
            new = rewrites.get(f"u{n}")
            if not new:
                continue
            s = rows[key[0]]
            absence._patch(s["content"], list(key[1]), new)
            rewrites_done[key] = True
            repo.upsert_report_section(job_id, key[0], s["title"], s["order_index"], s["content"],
                                       s.get("source_task_id"), heading_level=s.get("heading_level") or 1,
                                       meta=s.get("meta") or {})
            patched += 1
    log_doc = {"required_facts": len(req), "missing_facts": missing, "contradictions": [
        {k: c[k] for k in ("section_key", "sentence", "correction")} for c in contradictions],
        "forbidden_phrases": [{k: p[k] for k in ("section_key", "issue")} for p in phrases],
        "role_conflicts": [{"section_key": by_claim[r["id"]]["section_key"], "sentence": by_claim[r["id"]]["sentence"],
                            "person": r["person"], "word": r["word"]} for r in roles],
        "units_rewritten": patched, "skipped_for_budget": skipped, "absence": result["absence"], "errors": errors}
    storage.put_bytes(log_key(job_id), json.dumps(log_doc, indent=1).encode("utf-8"), content_type="application/json")
    fixed_ids = {c["id"] for c in contradictions
                 if rewrites_done.get((c["section_key"], tuple(c["path"])))} if edits and not skipped else set()
    g = consistency.gate(cmp["conflicts"], industry_modules.active(job))
    consistency.write_report(job_id, {
        "claims_checked": len(atoms), "sentences": len(claims), "groups": cmp["groups"],
        "conflicts_found": len(cmp["conflicts"]), "sentences_to_fix": len(cmp["fixes"]),
        "sentences_fixed": len(fixed_ids), "unresolved": [c for c in cmp["conflicts"] if not c["resolved"]],
        "conflicts": cmp["conflicts"], "gate": g})
    if g["status"] == "fail":  # reported, never blocks the run
        log.warning("consistency gate: %d unresolved conflicts on required metrics", len(g["unresolved_required"]))
    return {**result, "required": len(req), "missing": len(missing), "contradictions": len(contradictions),
            "phrases": len(phrases), "roles": len(roles), "rewritten": patched,
            "consistency": {"conflicts": len(cmp["conflicts"]), "to_fix": len(cmp["fixes"]), "gate": g["status"]}, "skipped_for_budget": skipped}
