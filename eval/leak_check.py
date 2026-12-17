"""Leak and bleed check for a generated report (EVALUATION ONLY: reads
tests/fixtures; generation code never imports this package).

    python -m eval.leak_check <report.docx> --company NAME [--health-ok]
           [--reference TEN_REPORT.docx] [--baseline OLD_REPORT.docx]

Prints:
- CARI leaks: names and distinctive figures from the CARI answer key that
  appear in another company's report (skipped when --company is CARI).
- Healthcare terms, by term (expected to be ~0 unless the company's own
  documents switched the medical module on: pass --health-ok then).
- Copied phrasing: 8-word sequences shared with the CARI reference report
  and with this company's own TEN report (--reference).
- Size and padding: words per Heading 1, "not in data room" lines,
  "unverified" labels -- and the same for --baseline, for a before/after.
"""
import argparse
import collections
import json
import pathlib
import re

from eval import report_text

ROOT = pathlib.Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests/fixtures/cari_health/cari_golden_findings.json"
CARI_REFERENCE = ROOT / "tests/fixtures/cari_health/CARI_Health_DD_Report_UPDATED_Nov_10_2026.docx"

HEALTH = re.compile(
    r"\bfda\b|510\(k\)|\bclia\b|reimburs\w*|clinical\w*|\bpatients?\b|specimens?|\bhospitals?\b|\bpayers?\b|\bcpt\b|"
    r"\birb\b|13485|de novo|\bpma\b|clearance|diagnostic\w*|\bassays?\b|point.of.care|physicians?|21 cfr|"
    r"\bhipaa\b|\bkols?\b|medicare|medicaid", re.I)
NOT_IN_ROOM = re.compile(r"not (?:provided |found |included )?in the data ?room|not in data ?room", re.I)
UNVERIFIED = re.compile(r"\(unverified\)|\bunverified\b", re.I)
COMMON = {"The", "This", "That", "Company", "Team", "None", "Seed", "Series", "Year", "Board", "Section", "Form",
          "CEO", "CSO", "CTO", "CFO", "June", "July", "August", "September", "October", "November", "December",
          "January", "February", "March", "April", "Delaware", "SAFE", "Preferred", "Common", "Note", "Notes",
          "Medicare", "Medicaid", "FDA", "NIH", "EBITDA", "Novo", "Sept"}
NAME_RE = re.compile(r"\b[A-Z][a-z]+(?:[A-Z][a-zA-Z]+)+\b|\b[A-Z]{3,}\b|\b[A-Z][a-z]{3,}\b")


def cari_markers() -> tuple[set[str], set[str]]:
    """Distinctive names and figures from the CARI answer key."""
    findings = json.loads(GOLDEN.read_text(encoding="utf-8"))["findings"]
    corpus = " ".join(f["finding"] for f in findings) + " " + report_text.full_text(
        report_text.load(str(CARI_REFERENCE)))
    lower = set(re.findall(r"\b[a-z][a-z-]+\b", corpus))
    names, values = set(), set()
    for f in findings:
        for n in NAME_RE.findall(f["finding"]):
            # Proper nouns only: never written in lowercase in the CARI
            # material, and not a short generic acronym (LLC, NDA, TAM...).
            if n in COMMON or n.lower() in lower or (n.isupper() and len(n) <= 5):
                continue
            names.add(n)
        for v in f.get("key_values") or []:
            digits = re.sub(r"\D", "", v).rstrip("0")
            # Round figures ($100,000), years and dates match by accident.
            if len(digits) >= 4 and not re.search(r"[A-Za-z]{3,}", v) and not re.fullmatch(r"(19|20)\d\d", v):
                values.add(v)
    names |= {"CARI"}
    return names, values


def grams(text: str, n: int = 8) -> set[tuple]:
    words = [w.strip(".,") for w in re.findall(r"[a-z0-9$%.,]+", text.lower()) if w.strip(".,")]
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def stats(units) -> dict:
    text = report_text.full_text(units)
    per_h1 = collections.Counter()
    for u in units:
        per_h1[u.h1] += len(u.text.split())
    return {"words": len(text.split()), "not_in_data_room": len(NOT_IN_ROOM.findall(text)),
            "unverified": len(UNVERIFIED.findall(text)), "per_h1": dict(per_h1),
            "health_terms": dict(collections.Counter(m.group(0).lower() for m in HEALTH.finditer(text))),
            "h2": sorted({(u.h1, u.h2) for u in units if u.h2})}


def check(path: str, company: str, health_ok: bool, reference: str | None, baseline: str | None) -> dict:
    units = report_text.load(path, company)
    text = report_text.full_text(units)
    out = {"report": path, "company": company, **stats(units)}
    if "cari" not in company.lower():
        names, values = cari_markers()
        own = {w for w in re.findall(r"[A-Za-z]+", company)}
        out["cari_names"] = sorted(n for n in names - own if re.search(rf"\b{re.escape(n)}\b", text))
        out["cari_values"] = sorted(v for v in values if v in text)
        ref = report_text.full_text(report_text.load(str(CARI_REFERENCE)))
        shared = grams(text) & grams(ref)
        out["shared_8grams_with_cari_reference"] = len(shared)
        out["shared_8gram_samples"] = [" ".join(g) for g in sorted(shared)[:: max(1, len(shared) // 8)][:8]]
    if reference:
        own_ref = report_text.full_text(report_text.load(reference, company))
        out["shared_8grams_with_own_ten_report"] = len(grams(text) & grams(own_ref))
        out["ten_report_words"] = len(own_ref.split())
    out["health_terms_total"] = sum(out["health_terms"].values())
    out["health_ok"] = health_ok
    if baseline:
        b = stats(report_text.load(baseline, company))
        out["baseline"] = {k: b[k] for k in ("words", "not_in_data_room", "unverified", "health_terms")}
        out["baseline"]["health_terms_total"] = sum(b["health_terms"].values())
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("report")
    ap.add_argument("--company", required=True)
    ap.add_argument("--health-ok", action="store_true", help="the medical module is on for this company")
    ap.add_argument("--reference", help="this company's TEN report (copied-phrasing check)")
    ap.add_argument("--baseline", help="an earlier generated report, for before/after")
    ap.add_argument("--json", help="write the full result here")
    a = ap.parse_args(argv)
    r = check(a.report, a.company, a.health_ok, a.reference, a.baseline)
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(r, indent=1), encoding="utf-8")
    b = r.get("baseline") or {}
    print(f"{a.company}: {r['words']:,} words" + (f" (baseline {b['words']:,})" if b else "")
          + (f"; TEN report {r['ten_report_words']:,}" if "ten_report_words" in r else ""))
    print(f"  'not in data room': {r['not_in_data_room']}" + (f" (baseline {b['not_in_data_room']})" if b else "")
          + f"; 'unverified': {r['unverified']}" + (f" (baseline {b['unverified']})" if b else ""))
    print(f"  healthcare terms: {r['health_terms_total']}" + (f" (baseline {b['health_terms_total']})" if b else "")
          + (" [module on: allowed]" if a.health_ok else "") + f" {r['health_terms']}")
    if "cari_names" in r:
        print(f"  CARI names: {r['cari_names'] or 'none'}; CARI figures: {r['cari_values'] or 'none'}; "
              f"8-word phrases shared with the CARI report: {r['shared_8grams_with_cari_reference']}")
        for g in r["shared_8gram_samples"]:
            print(f"    e.g. \"{g}\"")
    if "shared_8grams_with_own_ten_report" in r:
        print(f"  8-word phrases shared with its own TEN report: {r['shared_8grams_with_own_ten_report']}")
    print("  words per report: " + "; ".join(f"{h[:28]} {w:,}" for h, w in r["per_h1"].items()))


if __name__ == "__main__":
    main()
