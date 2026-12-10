"""Cross-section consistency pass (2.10).

1. The reading model extracts atomic claims (subject, attribute, value)
   from every factual sentence of the report -- and, in the same calls,
   from the authoritative lines: the computed spreadsheet facts and the
   Key Facts sheet.
2. Python groups claims by normalized subject + attribute (the ledger's
   keys) and compares values. The value to keep: a computed/Key Facts
   line first, then the fact ledger, then a clear majority of the report's
   own sections. Otherwise the conflict is unresolved.
3. Each sentence stating another value becomes a paragraph-only fix for
   the rewrite call (verify.run sends those in small batches).
4. consistency_report.json: claims checked, conflicts found / to fix /
   unresolved, and a gate that fails when unresolved conflicts touch a
   required metric (enforced only with CONSISTENCY_STRICT=1).
"""
import json
import logging
import os
import re
from collections import Counter

from app import doc_registry
from app import ledger as ledger_mod
from app import required_metrics, storage

log = logging.getLogger("consistency")

LINES_PER_CALL = 150
MAX_LINES = 1500
_FACTUAL = re.compile(r"\d|\b(director|board|observer|chair|founder|ceo|cfo|officer|signed|executed|unsigned|"
                      r"filed|recorded|draft)\b", re.I)


def report_key(job_id) -> str:
    return f"reports/{job_id}/consistency_report.json"


def _authority_lines(job: dict) -> list[str]:
    from app import evidence
    sf = job.get("structured_facts") or {}
    lines = [f for f in sf.get("facts") or []]
    kf = evidence.render_key_facts(job.get("key_facts"))
    lines += [l[2:] for l in kf.splitlines() if l.startswith("- ")]
    return [l for l in lines if _FACTUAL.search(l)][:300]


def extract(company_name: str, sentences: list[dict], authority: list[str]) -> list[dict]:
    """[{id, subject, attribute, value, kind}] for report sentences
    (kind "report", id = sentence id) and authority lines (kind "authority")."""
    from app import claude_client

    lines = [(f"A{n}", t[:400]) for n, t in enumerate(authority)] + \
            [(s["id"], s["sentence"][:400]) for s in sentences[:MAX_LINES]]
    out = []
    for i in range(0, len(lines), LINES_PER_CALL):
        chunk = lines[i:i + LINES_PER_CALL]
        ids = {cid for cid, _ in chunk}
        try:
            claims = claude_client.extract_claims(company_name, chunk)
        except Exception as exc:  # one failed batch must not stop the pass
            log.warning("claim extraction failed for a batch: %s", exc)
            continue
        out += [{"id": c.id, "subject": c.subject, "attribute": c.attribute, "value": c.value,
                 "as_of": c.as_of, "kind": "authority" if c.id.startswith("A") else "report"}
                for c in claims if c.id in ids]
    return out


def compare(claims: list[dict], sentences: dict[str, dict], ledger: dict | None, own: set[str]) -> dict:
    """Group claims and decide each conflict. Returns {"groups": n,
    "conflicts": [...], "fixes": [...]} -- fixes are per report sentence."""
    led = {}
    for f in (ledger or {}).get("facts") or []:
        if f["status"] != "unresolved":
            led[(ledger_mod.subject_key(f["subject"], own), ledger_mod.attribute_key(f["attribute"]))] = f
    groups: dict[tuple, list[dict]] = {}
    for c in claims:
        key = (ledger_mod.subject_key(c["subject"], own), ledger_mod.attribute_key(c["attribute"]))
        when = doc_registry.parse_date(c.get("as_of"))[:7] or " ".join(ledger_mod._words(c.get("as_of") or ""))
        if key[1]:
            # Values for different dates / periods / scenarios are not conflicts.
            groups.setdefault((*key, when), []).append(c)
    conflicts, fixes = [], []
    for key, cs in groups.items():
        report = [c for c in cs if c["kind"] == "report"]
        values = {ledger_mod._value_key(c["value"]) for c in cs}
        if len(report) == 0 or len(values) < 2:
            continue
        auth = [c for c in cs if c["kind"] == "authority"]
        auth_vals = Counter(ledger_mod._value_key(c["value"]) for c in auth)
        keep, why, keep_text = None, "", None
        if auth_vals and len(auth_vals) == 1:
            keep, why = next(iter(auth_vals)), "computed facts / Key Facts"
            keep_text = auth[0]["value"]
        elif key[:2] in led and not key[2]:
            f = led[key[:2]]
            keep, why, keep_text = ledger_mod._value_key(f["value"]), f"the fact ledger ({f['source']})", f["value"]
        else:
            counts = Counter(ledger_mod._value_key(c["value"]) for c in report).most_common()
            if len(counts) > 1 and counts[0][1] >= 2 and counts[0][1] > counts[1][1]:
                keep, why = counts[0][0], "majority of the report's sections"
                keep_text = next(c["value"] for c in report if ledger_mod._value_key(c["value"]) == keep)
        sections = sorted({sentences[c["id"]]["section_key"] for c in report if c["id"] in sentences})
        conflict = {"subject": cs[0]["subject"], "attribute": cs[0]["attribute"],
                    "values": sorted({c["value"] for c in cs}), "sections": sections,
                    "as_of": cs[0].get("as_of") or "", "keep": keep_text, "basis": why,
                    "resolved": keep is not None}
        conflicts.append(conflict)
        if keep is None:
            continue
        for c in report:
            if ledger_mod._value_key(c["value"]) != keep and c["id"] in sentences:
                fixes.append({"id": c["id"], "fix": f"If this sentence states \"{c['value']}\" as the {c['attribute']} "
                                                    f"of {c['subject']}, change it to {keep_text} (per {why}); "
                                                    f"leave it if it clearly refers to another date, scenario or "
                                                    f"item. Keep everything else."})
    return {"groups": len(groups), "conflicts": conflicts, "fixes": fixes}


def gate(conflicts: list[dict]) -> dict:
    """Unresolved conflicts on a required metric fail the gate."""
    pats = [re.compile(m["ledger"], re.I) for ms in required_metrics.load().values() for m in ms if m.get("ledger")]
    bad = [c for c in conflicts if not c["resolved"] and any(p.search(c["attribute"]) for p in pats)]
    return {"status": "fail" if bad else "pass", "unresolved_required": bad,
            "strict": os.environ.get("CONSISTENCY_STRICT") == "1"}


def write_report(job_id, doc: dict) -> None:
    storage.put_bytes(report_key(job_id), json.dumps(doc, indent=1).encode("utf-8"), content_type="application/json")
