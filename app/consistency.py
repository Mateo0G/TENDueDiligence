"""Cross-section consistency pass (2.10).

1. The reading model extracts atomic claims (subject, attribute, value)
   from every factual sentence of the report -- and, in the same calls,
   from the authoritative lines: the computed spreadsheet facts and the
   Key Facts sheet.
2. Python groups claims by normalized subject + attribute (the ledger's
   keys) and compares values. The value to keep: a computed/Key Facts
   line first, then the fact ledger; a clear majority of the report's
   own sections is only reported, never rewritten. Values that differ only in
   format, rounding or unit scale are the same value.
3. Each sentence stating another value becomes a paragraph-only fix for
   the rewrite call (verify.run sends those in small batches).
4. consistency_report.json: claims checked, conflicts found / to fix /
   unresolved, and a gate that reports "fail" when unresolved conflicts
   touch a required metric. The gate is reported only; it never stops a run.
"""
import json
import logging
import re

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


_NUM = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|m|mm|million|b|billion|bn)?\b", re.I)
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mm": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9, "bn": 1e9}


def _numbers(v: str) -> list[tuple[float, float]]:
    """(value, rounding unit) for each number in a value string."""
    out = []
    for m in _NUM.finditer(v or ""):
        raw = m.group(1).replace(",", "")
        try:
            n = float(raw)
        except ValueError:
            continue
        dec = len(raw.split(".")[1]) if "." in raw else 0
        scale = _SCALE.get((m.group(2) or "").lower(), 1)
        out.append((n * scale, 10 ** -dec * scale))
    return out


def _num_eq(a: tuple[float, float], b: tuple[float, float]) -> bool:
    (x, ux), (y, uy) = a, b
    for k in (1, 1e3, 1e6, 1e-3, 1e-6):   # "$43.8M" vs "43,800" (in thousands)
        yy, uu = y * k, uy * k
        if abs(x - yy) <= max(0.5 * max(ux, uu), 0.006 * max(abs(x), abs(yy))):
            return True
    return False


def same_value(a: str, b: str) -> bool:
    """Equal allowing format, rounding and unit-scale differences, or when
    one value's figures are all contained in the other's."""
    da, db = doc_registry.parse_date(a), doc_registry.parse_date(b)
    na, nb = _numbers(a), _numbers(b)
    dateish = re.compile(r"[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2}|\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b")
    if da and db and dateish.search(a) and dateish.search(b):
        return da == db
    if na and nb:
        small, big = (na, nb) if len(na) <= len(nb) else (nb, na)
        return all(any(_num_eq(x, y) for y in big) for x in small)
    ta, tb = " ".join(ledger_mod._words(a)), " ".join(ledger_mod._words(b))
    return ta == tb or (bool(ta) and bool(tb) and (ta in tb or tb in ta))


def _clusters(values: list[str]) -> list[list[str]]:
    out: list[list[str]] = []
    for v in values:
        for c in out:
            if same_value(v, c[0]):
                c.append(v)
                break
        else:
            out.append([v])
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
        if not report or len(_clusters([c["value"] for c in cs])) < 2:
            continue
        auth = [c for c in cs if c["kind"] == "authority"]
        auth_clusters = _clusters([c["value"] for c in auth])
        keep_text, why = None, ""
        if len(auth_clusters) == 1:
            keep_text, why = auth_clusters[0][0], "computed facts / Key Facts"
        elif key[:2] in led and not key[2]:
            f = led[key[:2]]
            keep_text, why = f["value"], f"the fact ledger ({f['source']})"
        sections = sorted({sentences[c["id"]]["section_key"] for c in report if c["id"] in sentences})
        counts = sorted(((len(c), c[0]) for c in _clusters([c["value"] for c in report])), reverse=True)
        conflicts.append({"subject": cs[0]["subject"], "attribute": cs[0]["attribute"],
                          "as_of": cs[0].get("as_of") or "", "values": sorted({c["value"] for c in cs}),
                          "sections": sections, "keep": keep_text, "basis": why, "resolved": keep_text is not None,
                          # reported for review; a majority never triggers a rewrite
                          "majority": counts[0][1] if len(counts) > 1 and counts[0][0] > counts[1][0] else None})
        if keep_text is None:
            continue
        for c in report:
            if not same_value(c["value"], keep_text) and c["id"] in sentences:
                fixes.append({"id": c["id"], "fix": f"If this sentence states \"{c['value']}\" as the {c['attribute']} "
                                                    f"of {c['subject']}, change it to {keep_text} (per {why}); "
                                                    f"leave it if it clearly refers to another date, scenario or "
                                                    f"item. Keep everything else."})
    return {"groups": len(groups), "conflicts": conflicts, "fixes": fixes}


def gate(conflicts: list[dict], modules: tuple[str, ...] = ()) -> dict:
    """Unresolved conflicts on a required metric fail the gate."""
    pats = [re.compile(m["ledger"], re.I) for r in required_metrics.reports(modules)
            for m in required_metrics.metrics_for(r, modules) if m.get("ledger")]
    bad = [c for c in conflicts if not c["resolved"] and any(p.search(c["attribute"]) for p in pats)]
    return {"status": "fail" if bad else "pass", "unresolved_required": bad}


def write_report(job_id, doc: dict) -> None:
    storage.put_bytes(report_key(job_id), json.dumps(doc, indent=1).encode("utf-8"), content_type="application/json")
