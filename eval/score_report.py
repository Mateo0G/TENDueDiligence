"""Score a generated DD report against golden findings, the way the
reviewer does: each finding is full (1), partial (0.5), missing (0) or
contradicts (0, logged as a factual error).

    python -m eval.score_report <report.docx|.md> [--golden PATH] [--company NAME]
           [--runs 2] [--label TEXT] [--out eval/results]

One judge call per evaluation section (8 per run). Context per finding: the
section's text, the Executive Summary paragraph for that section, and
passages elsewhere in the report containing one of the finding's key values
or names (number-normalized), never the whole report.

Writes eval/results/<timestamp>[-label]/scores.json and summary.md, with a
diff against the previous run on the same golden set. EVALUATION ONLY: this
package reads tests/fixtures; generation code never imports it.
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import json
import pathlib
import re
import sys

import yaml

from eval import judge, normalize, overlap, report_text

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_GOLDEN = ROOT / "tests/fixtures/cari_health/cari_golden_findings.json"
DEFAULT_REFERENCE = ROOT / "tests/fixtures/cari_health/CARI_Health_DD_Report_UPDATED_Nov_10_2026.docx"
SECTION_MAP = ROOT / "eval/section_map.yaml"
MAX_SECTION_CHARS = 160_000
MAX_EXTRA_PER_FINDING = 10
MAX_EXTRA_CHARS = 40_000
NAME_RE = re.compile(r"\b[A-Z][a-z]+(?:[A-Z][a-zA-Z]+)+\b|\b[A-Z]{3,}\b|\b[A-Z][a-z]{3,}\b")
COMMON_CAPS = {"The", "This", "That", "Company", "Team", "None", "Seed", "Series", "Year", "June", "July", "August",
               "September", "October", "November", "December", "January", "February", "March", "April", "Board",
               "Medicare", "Medicaid", "Delaware", "Section", "FDA", "NIH", "Form", "CEO", "CSO", "CTO"}


def _map():
    with open(SECTION_MAP, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _section_of(u, m) -> str | None:
    if u.h1 == m["executive_summary"]["heading"]:
        return None
    return m["reports"].get(u.h1)


def _es_section(u, m) -> str | None:
    if u.h1 != m["executive_summary"]["heading"]:
        return None
    return m["executive_summary"]["subsections"].get(u.h2)


def _names(f: dict) -> set[str]:
    return {n for n in NAME_RE.findall(f["finding"]) if n not in COMMON_CAPS}


def _literal_must_not(f: dict) -> list[str]:
    """must_not_say entries that are literal values ("$5.26 per share")
    rather than descriptions -- searched for across the whole report."""
    return [s for s in f.get("must_not_say", []) if re.search(r"\d", s) and len(s) < 40]


def build_prompts(units, findings, m) -> dict[str, dict]:
    by_section = {s: [f for f in findings if f["section"] == s] for s in m["sections"]}
    prompts = {}
    for section, fs in by_section.items():
        if not fs:
            continue
        sec_units = [u for u in units if _section_of(u, m) == section]
        es_units = [u for u in units if _es_section(u, m) == section]
        sec_text, cur = [], None
        for u in sec_units:
            head = f"{u.h1} > {u.h2}" if u.h2 else u.h1
            if head != cur:
                sec_text.append(f"\n[{head}]")
                cur = head
            sec_text.append(u.text)
        sec_text = "\n".join(sec_text)[:MAX_SECTION_CHARS]
        es_text = "\n".join(u.text for u in es_units)
        provided = sec_text + "\n" + es_text
        provided_nums = normalize.numbers(provided)

        lines = [f"## Evaluation section: {section}", "", "### Findings to score"]
        extra_blocks, extra_chars, hints = [], 0, {}
        others = [u for u in units if u not in sec_units and u not in es_units]
        for f in fs:
            located = [k for k in f["key_values"] if normalize.key_value_present(k, provided, provided_nums)]
            # Passages elsewhere: a key value, a name from the finding, or a literal must-not-say value.
            needles_kv = f["key_values"]
            names = _names(f)
            lits = _literal_must_not(f)
            picked = []
            for u in others:
                t = u.text
                if (any(normalize.key_value_present(k, t) for k in needles_kv if re.search(r"\d", k))
                        or any(re.search(rf"\b{re.escape(n)}\b", t) for n in names)
                        or any(normalize.key_value_present(l, t) for l in lits)):
                    picked.append(u)
                if len(picked) >= MAX_EXTRA_PER_FINDING:
                    break
            for u in picked:
                block = f"[{f['id']}] ({u.h1}{' > ' + u.h2 if u.h2 else ''}): {u.text}"
                if extra_chars + len(block) > MAX_EXTRA_CHARS:
                    break
                extra_blocks.append(block)
                extra_chars += len(block)
            all_text = provided + "\n" + "\n".join(u.text for u in picked)
            located_any = [k for k in f["key_values"] if normalize.key_value_present(k, all_text)]
            hints[f["id"]] = {"located_in_section_or_summary": located,
                              "located_anywhere_provided": located_any,
                              "not_located": [k for k in f["key_values"] if k not in located_any]}
            lines += [
                f"[{f['id']}] {f['finding']}",
                f"  key values: {json.dumps(f['key_values'], ensure_ascii=False)}",
                f"  expected stance: {f.get('expected_stance') or '(none)'}",
                f"  must not say: {json.dumps(f.get('must_not_say', []), ensure_ascii=False)}",
                f"  located by string match: {json.dumps(located_any, ensure_ascii=False)}; "
                f"not located: {json.dumps(hints[f['id']]['not_located'], ensure_ascii=False)}",
            ]
        lines += ["", "### Executive Summary paragraph(s) for this section", es_text or "(none)",
                  "", "### Report section text", sec_text or "(this section is absent from the report)",
                  "", "### Passages elsewhere in the report mentioning these findings' key values or names",
                  "\n".join(extra_blocks) or "(none)",
                  "", f"Return one result per finding id: {', '.join(f['id'] for f in fs)}."]
        prompts[section] = {"user": "\n".join(lines), "ids": [f["id"] for f in fs], "hints": hints}
    return prompts


def judge_all(prompts: dict) -> tuple[dict, float]:
    results, cost = {}, 0.0
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(judge.call, p["user"]): s for s, p in prompts.items()}
        for fut in cf.as_completed(futs):
            s = futs[fut]
            verdicts, usage = fut.result()
            cost += judge.cost_usd(usage)
            by_id = {v["id"]: v for v in verdicts}
            for fid in prompts[s]["ids"]:
                v = by_id.get(fid) or {"id": fid, "verdict": "missing", "score": 0.0,
                                       "evidence_quote": "", "reason": "judge returned no verdict"}
                results[fid] = _guard({**v, "section": s, "hints": prompts[s]["hints"][fid]})
    return results, cost


def _guard(r: dict) -> dict:
    """A "full" verdict needs every numeric key value somewhere in the text
    the judge saw (Python string match, normalized). If one is absent the
    verdict is "partial" -- the judge can't have seen it."""
    absent = [k for k in r["hints"]["not_located"] if re.search(r"\d", k)]
    if r["verdict"] == "full" and absent:
        r = {**r, "verdict": "partial", "score": judge.SCORES["partial"],
             "reason": r["reason"] + f" [guard: numeric key values not in the text: {', '.join(absent)}]"}
    return r


def aggregate(results: dict, findings: list[dict], sections: list[str]) -> dict:
    per = {}
    for s in sections:
        ids = [f["id"] for f in findings if f["section"] == s]
        if ids:
            per[s] = round(100 * sum(results[i]["score"] for i in ids) / len(ids), 1)
    counts = {k: sum(1 for r in results.values() if r["verdict"] == k) for k in judge.SCORES}
    overall = round(100 * sum(r["score"] for r in results.values()) / len(results), 1)
    return {"overall": overall, "per_section": per, "counts": counts}


def _previous(out_dir: pathlib.Path, golden_name: str, exclude: pathlib.Path) -> dict | None:
    runs = sorted(p for p in out_dir.glob("*/scores.json") if p.parent != exclude)
    for p in reversed(runs):
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("golden") == golden_name:
            return d
    return None


def summary_md(doc: dict, findings: list[dict], prev: dict | None) -> str:
    agg = doc["aggregate"]
    L = [f"# Score: {doc['report']}", "",
         f"- run: {doc['timestamp']}{' (' + doc['label'] + ')' if doc.get('label') else ''}",
         f"- **overall: {agg['overall']}%**" + (f" (previous {prev['aggregate']['overall']}%, "
                                                 f"{agg['overall'] - prev['aggregate']['overall']:+.1f})" if prev else ""),
         f"- full {agg['counts']['full']} · partial {agg['counts']['partial']} · missing {agg['counts']['missing']} · "
         f"contradicts {agg['counts']['contradicts']}",
         f"- judge cost: ${doc['judge_cost_usd']:.2f}" + (f" · determinism: second run {doc['determinism']['overall_2']}% "
                                                          f"({doc['determinism']['delta']:+.1f} pts, "
                                                          f"{len(doc['determinism']['disagreements'])} verdicts differ)"
                                                          if doc.get("determinism") else ""),
         f"- wording overlap with the reference (reported, not optimized): {doc['wording_overlap_pct']}%", "",
         "| Section | Score | Previous |", "|---|---|---|"]
    for s, v in agg["per_section"].items():
        pv = prev["aggregate"]["per_section"].get(s) if prev else None
        L.append(f"| {s} | {v}% | {'' if pv is None else f'{pv}% ({v - pv:+.1f})'} |")
    contra = [(fid, r) for fid, r in doc["results"].items() if r["verdict"] == "contradicts"]
    L += ["", f"## Contradictions ({len(contra)})"]
    for fid, r in sorted(contra):
        L.append(f"- **{fid}**: {r['reason']} Quote: “{r['evidence_quote']}”")
    if prev:
        changed = [(fid, prev["results"][fid]["verdict"], r["verdict"]) for fid, r in doc["results"].items()
                   if fid in prev["results"] and prev["results"][fid]["verdict"] != r["verdict"]]
        L += ["", f"## Changed since previous run ({len(changed)})"]
        L += [f"- {fid}: {a} → {b}" for fid, a, b in sorted(changed)]
    L += ["", "## All findings", "", "| id | verdict | reason |", "|---|---|---|"]
    for f in findings:
        r = doc["results"][f["id"]]
        L.append(f"| {f['id']} | {r['verdict']} | {r['reason'].replace('|', '/')} |")
    return "\n".join(L) + "\n"


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):  # Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("report")
    ap.add_argument("--golden", default=str(DEFAULT_GOLDEN))
    ap.add_argument("--reference", default=str(DEFAULT_REFERENCE), help="approved report, for the overlap metric only")
    ap.add_argument("--company", default=None, help="company name to strip from headings")
    ap.add_argument("--runs", type=int, default=1, help="2 = judge twice and report determinism")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", default=str(ROOT / "eval/results"))
    ap.add_argument("--dry-run", action="store_true", help="build prompts and hints only, no judge calls")
    a = ap.parse_args(argv)

    golden = json.loads(pathlib.Path(a.golden).read_text(encoding="utf-8"))
    findings = golden["findings"]
    company = a.company or golden.get("_meta", {}).get("company", "").replace(", Inc.", "")
    m = _map()
    units = report_text.load(a.report, company)
    unmapped = sorted({u.h1 for u in units if u.h1 and _section_of(u, m) is None and _es_section(u, m) is None
                       and u.h1 != m["executive_summary"]["heading"]})
    prompts = build_prompts(units, findings, m)
    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = pathlib.Path(a.out) / (ts + (f"-{re.sub(r'[^\w-]+', '_', a.label)}" if a.label else ""))
    out.mkdir(parents=True, exist_ok=True)
    if a.dry_run:
        for s, p in prompts.items():
            (out / f"prompt_{s}.txt").write_text(p["user"], encoding="utf-8")
        print(f"dry run: {len(prompts)} prompts, {sum(len(p['user']) for p in prompts.values()):,} chars -> {out}")
        print("headings not mapped to a section:", unmapped)
        return

    results, cost = judge_all(prompts)
    doc = {"golden": pathlib.Path(a.golden).name, "report": str(a.report), "label": a.label, "timestamp": ts,
           "judge_model": judge.JUDGE_MODEL, "results": results,
           "aggregate": aggregate(results, findings, m["sections"]), "unmapped_headings": unmapped}
    if a.runs >= 2:
        results2, cost2 = judge_all(prompts)
        cost += cost2
        agg2 = aggregate(results2, findings, m["sections"])
        doc["determinism"] = {
            "overall_2": agg2["overall"], "delta": round(agg2["overall"] - doc["aggregate"]["overall"], 1),
            "per_section_2": agg2["per_section"],
            "disagreements": {fid: [results[fid]["verdict"], results2[fid]["verdict"]] for fid in results
                              if results[fid]["verdict"] != results2[fid]["verdict"]}}
    doc["judge_cost_usd"] = round(cost, 4)
    try:
        doc["wording_overlap_pct"] = overlap.overlap_pct(report_text.full_text(units),
                                                         report_text.full_text(report_text.load(a.reference, company)))
    except Exception as exc:  # the overlap metric is informational only
        doc["wording_overlap_pct"] = None
        print("overlap metric skipped:", exc, file=sys.stderr)
    prev = _previous(pathlib.Path(a.out), doc["golden"], out)
    (out / "scores.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    md = summary_md(doc, findings, prev)
    (out / "summary.md").write_text(md, encoding="utf-8")
    print(md.split("## All findings")[0])
    print(f"-> {out}")


if __name__ == "__main__":
    main()
