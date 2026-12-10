"""Required-metrics schema (2.6): config/required_metrics.yaml lists, per
report, the metrics it must state -- from the fact ledger or the computed
spreadsheet facts, or else "not in data room". The executive summary gets
every report's headline metrics.

Each drafting part gets its checklist with ledger values pre-filled;
the verification pass then checks that every ledger-backed figure appears
in its report and repairs the best-matching paragraph if not.
"""
import functools
import pathlib
import re

import yaml

PATH = pathlib.Path(__file__).resolve().parent.parent / "config" / "required_metrics.yaml"
MAX_VALUES = 3
MAX_CHECKS = 12


@functools.lru_cache(maxsize=1)
def load() -> dict[str, list[dict]]:
    return yaml.safe_load(PATH.read_text(encoding="utf-8")) or {}


def metrics_for(report: str) -> list[dict]:
    cfg = load()
    if report == "executive_summary":
        return [{**m, "report": r} for r, ms in cfg.items() for m in ms if m.get("headline")]
    return [{**m, "report": report} for m in cfg.get(report) or []]


def matches(metric: dict, ledger: dict | None) -> list[dict]:
    """Ledger facts for a metric, most authoritative and latest first;
    unresolved ones last."""
    if not ledger or not metric.get("ledger"):
        return []
    rx = re.compile(metric["ledger"], re.I)
    hits = [f for f in ledger.get("facts") or [] if rx.search(f.get("attribute") or "")]
    hits.sort(key=lambda f: (f["status"] != "unresolved", f["authority"], f["as_of"] or ""), reverse=True)
    return hits[:MAX_VALUES]


def render(report: str, ledger: dict | None) -> str:
    ms = metrics_for(report)
    if not ms:
        return ""
    head = ("### Headline metrics the executive summary must state" if report == "executive_summary"
            else "### Required metrics for this report")
    lines = [head, "State each with the exact figure, its date and its source document. Where the data room has "
                   "no source for one, write \"not in data room\" in one line and add it to the follow-up items. "
                   "Use the computed facts for prices, share counts, conversion and runway."]
    for m in ms:
        vals = "; ".join(f"{f['subject']} {f['attribute']}: {f['value']}"
                         + (f" (as of {f['as_of']}" if f["as_of"] else " (") + f", per {f['source']})"
                         + (" [UNRESOLVED]" if f["status"] == "unresolved" else "")
                         for f in matches(m, ledger))
        lines.append(f"- {m['label']}" + (f" -- ledger: {vals}" if vals else ""))
    return "\n".join(lines)


_FIGURE = re.compile(r"\$?\d[\d,]*(?:\.\d+)?(?:\s?(?:%|million|billion|[kmb]\b))?", re.I)


def _token(value: str) -> str | None:
    """The figure the report must contain: the value's most significant
    number as written ("$256,500" -> "256,500"); None for values without a
    meaningful figure (years and single digits are too easy to match by
    accident)."""
    best = None
    for m in _FIGURE.finditer(value or ""):
        digits = re.sub(r"\D", "", m.group(0).split(".")[0])
        raw = m.group(0).lstrip("$").strip()
        scaled = re.search(r"(million|billion|[mb])$", raw, re.I) and "." in raw
        if (len(digits) < 3 and not scaled) or re.fullmatch(r"(19|20)\d\d", raw):
            continue
        if scaled:
            digits = "000" + digits  # "$1.2 million" outranks "$450"
        if best is None or len(digits) > len(re.sub(r"\D", "", best.split(".")[0])):
            best = re.sub(r"\s?(%|million|billion|[kmb])$", "", raw, flags=re.I)
    return best


def check_items(report: str, ledger: dict | None) -> list[dict]:
    """(report, token, fact) for verify.required_facts: the top ledger
    value of each metric, when it carries a figure and is resolved."""
    out = []
    for m in metrics_for(report):
        f = next((x for x in matches(m, ledger) if x["status"] != "unresolved" and x["authority"] >= 3), None)
        tok = _token(f["value"]) if f else None
        if tok:
            out.append({"report": report, "token": tok, "fact":
                        f"{m['label'].split(':')[0]}: {f['subject']} {f['attribute']} {f['value']}"
                        + (f" as of {f['as_of']}" if f["as_of"] else "") + f" (per {f['source']})"})
        if len(out) >= MAX_CHECKS:
            break
    return out
