"""Required-metrics schema (2.6): config/required_metrics.yaml lists, per
report, the metrics it must state -- from the fact ledger or the computed
spreadsheet facts; metrics with no source go to the Open Items report. The executive summary gets
every report's headline metrics.

Each drafting part gets its checklist with ledger values pre-filled;
the verification pass then checks that every ledger-backed figure appears
in its report and repairs the best-matching paragraph if not.
"""
import functools
import pathlib
import re

import yaml

from app import industry_modules

PATH = pathlib.Path(__file__).resolve().parent.parent / "config" / "required_metrics.yaml"
MAX_VALUES = 3
MAX_CHECKS = 12


@functools.lru_cache(maxsize=1)
def load() -> dict[str, list[dict]]:
    return yaml.safe_load(PATH.read_text(encoding="utf-8")) or {}


def _merged(report: str, modules: tuple[str, ...]) -> list[dict]:
    """The base metrics of a report with the active industry modules'
    metrics merged in: a module metric with a base metric's id replaces it,
    others are added."""
    out = list(load().get(report) or [])
    for m in industry_modules.metrics(report, modules):
        i = next((k for k, b in enumerate(out) if b.get("id") == m.get("id")), None)
        if i is None:
            out.append(m)
        else:
            out[i] = m
    return out


def reports(modules: tuple[str, ...] = ()) -> list[str]:
    return list(dict.fromkeys(list(load()) + sorted(industry_modules.metric_reports(modules))))


def metrics_for(report: str, modules: tuple[str, ...] = ()) -> list[dict]:
    if report == "executive_summary":
        return [{**m, "report": r} for r in reports(modules) for m in _merged(r, modules) if m.get("headline")]
    return [{**m, "report": report} for m in _merged(report, modules)]


def matches(metric: dict, ledger: dict | None) -> list[dict]:
    """Ledger facts for a metric, most authoritative and latest first;
    unresolved ones last."""
    if not ledger or not metric.get("ledger"):
        return []
    rx = re.compile(metric["ledger"], re.I)
    hits = [f for f in ledger.get("facts") or [] if rx.search(f.get("attribute") or "")]
    hits.sort(key=lambda f: (f["status"] != "unresolved", f["authority"], f["as_of"] or ""), reverse=True)
    return hits[:MAX_VALUES]


def render(report: str, ledger: dict | None, modules: tuple[str, ...] = ()) -> str:
    ms = metrics_for(report, modules)
    if not ms:
        return ""
    head = ("### Headline metrics the executive summary must state" if report == "executive_summary"
            else "### Required metrics for this report")
    lines = [head, "State each one the data room supports, with the exact figure, its date and its source "
                   "document. Leave out of the prose any metric the data room has no source for (the Open Items "
                   "report lists missing information); mention its absence only where it changes this report's "
                   "conclusion, once. Use the computed facts for prices, share counts, conversion and runway."]
    for m in ms:
        vals = "; ".join(f"{f['subject']} {f['attribute']}: {f['value']}"
                         + (f" (as of {f['as_of']}" if f["as_of"] else " (") + f", per {f['source']})"
                         + (" [UNRESOLVED]" if f["status"] == "unresolved" else "")
                         for f in matches(m, ledger))
        lines.append(f"- {m['label']}" + (f" -- ledger: {vals}" if vals else ""))
    return "\n".join(lines)


def render_unsourced(ledger: dict | None, modules: tuple[str, ...] = ()) -> str:
    """For the Open Items report: every required metric with no ledger
    value, by report -- the reports leave these out of their prose."""
    rows = [f"- {r}: {m['label']}" for r in reports(modules) for m in metrics_for(r, modules)
            if m.get("ledger") and not matches(m, ledger)]
    if not rows:
        return ""
    return ("### Required metrics with no source in the data room (record each as an open item; group by "
            "report area; skip any that the drafted reports show are not relevant to this company)\n"
            + "\n".join(rows))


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


def check_items(report: str, ledger: dict | None, modules: tuple[str, ...] = ()) -> list[dict]:
    """(report, token, fact) for verify.required_facts: the top ledger
    value of each metric, when it carries a figure and is resolved."""
    out = []
    for m in metrics_for(report, modules):
        f = next((x for x in matches(m, ledger) if x["status"] != "unresolved" and x["authority"] >= 3), None)
        tok = _token(f["value"]) if f else None
        if tok:
            out.append({"report": report, "token": tok, "fact":
                        f"{m['label'].split(':')[0]}: {f['subject']} {f['attribute']} {f['value']}"
                        + (f" as of {f['as_of']}" if f["as_of"] else "") + f" (per {f['source']})"})
        if len(out) >= MAX_CHECKS:
            break
    return out
