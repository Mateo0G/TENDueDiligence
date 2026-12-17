"""Optional industry modules (config/industry_modules/<name>.yaml).

The base report outline, prompts, calibration rules and required metrics
are industry-neutral. A module adds what one industry needs -- replacement
subsection titles and guidance, extra calibration rules, extra or replaced
required metrics, extra research instructions -- and is switched on only by
the company's own documents (app/profile.py stores the active modules on
the job). With no module active, a report is drafted from the base alone.
"""
import dataclasses
import functools
import pathlib
import re

import yaml

DIR = pathlib.Path(__file__).resolve().parent.parent / "config" / "industry_modules"


@functools.lru_cache(maxsize=1)
def catalog() -> dict[str, dict]:
    out = {}
    for path in sorted(DIR.glob("*.yaml")):
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        cfg.setdefault("label", path.stem)
        out[path.stem] = cfg
    return out


def keyword_hits(name: str, text: str) -> int:
    low = (text or "").lower()
    return sum(1 for k in catalog()[name].get("keywords") or [] if re.search(re.escape(str(k).lower()), low))


def active(job: dict | None) -> tuple[str, ...]:
    """Names of the modules switched on for this job, in catalog order."""
    names = ((job or {}).get("profile") or {}).get("modules") or []
    names = {m["name"] if isinstance(m, dict) else m for m in names}
    return tuple(n for n in catalog() if n in names)


@functools.lru_cache(maxsize=16)
def inactive_terms(modules: tuple[str, ...]) -> "re.Pattern | None":
    """One pattern for the industry terms of every module that is OFF for
    this job (prompt text using them is dropped), or None."""
    terms = [t for n, c in catalog().items() if n not in modules for t in c.get("terms") or []]
    return re.compile("|".join(f"(?:{t})" for t in terms), re.I) if terms else None


def apply_outline(reports, modules: tuple[str, ...]):
    """`reports` with each active module's title/guidance replacements."""
    from app.sections_spec import INTRO, _intro

    by_key = {r.key: r for r in reports}
    for name in modules:
        for report_key, subs in (catalog()[name].get("outline") or {}).items():
            report = by_key.get(report_key)
            if report is None:
                continue
            new_subs = []
            for sub in report.subs:
                o = (subs or {}).get(sub.key)
                if not o:
                    new_subs.append(sub)
                elif sub.key == INTRO:
                    new_subs.append(_intro(str(o.get("extra") or "").strip()))
                else:
                    new_subs.append(dataclasses.replace(
                        sub, title=str(o.get("title") or sub.title).strip(),
                        guidance=" ".join(str(o.get("guidance") or sub.guidance).split())))
            by_key[report_key] = dataclasses.replace(report, subs=tuple(new_subs))
    return tuple(by_key[r.key] for r in reports)


def calibration(modules: tuple[str, ...]) -> str:
    parts = [f"### Additional calibration rules: {catalog()[n]['label']}\n{catalog()[n]['calibration'].strip()}"
             for n in modules if catalog()[n].get("calibration")]
    return "\n\n".join(parts)


def metrics(report: str, modules: tuple[str, ...]) -> list[dict]:
    out = []
    for n in modules:
        out += list((catalog()[n].get("metrics") or {}).get(report) or [])
    return out


def metric_reports(modules: tuple[str, ...]) -> set[str]:
    return {r for n in modules for r in (catalog()[n].get("metrics") or {})}


def research(topic: str, modules: tuple[str, ...]) -> str:
    return " ".join(" ".join(str(catalog()[n].get("research", {}).get(topic) or "").split())
                    for n in modules).strip()
