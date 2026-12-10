"""Ground rule: the evaluation answer key never reaches generation.

1. No generation file opens or imports anything under tests/ (fixtures or
   golden sets) or the retired full-text style guide.
2. No generation file contains a distinctive value from the golden
   findings (figures, filing numbers, names) -- i.e. nothing CARI-specific
   is hardcoded into prompts, config or reference data. Skipped when the
   local-only fixture is absent (it is git-ignored).
"""
import ast
import json
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests/fixtures/cari_health/cari_golden_findings.json"
GENERATION_DIRS = ["app", "calc", "config", "prompts", "reference"]
TEXT_EXTS = {".py", ".yaml", ".yml", ".md", ".json", ".txt"}
# Evaluation code that lives in app/ (served by the web app for scoring
# only); generation modules must not import it -- checked below.
EVAL_MODULES: set[str] = set()
EVAL_IMPORT_NAMES = {"eval"}

# Domain vocabulary that appears in the golden findings but is generic to
# due diligence, not CARI-specific.
GENERIC = {
    "510(k)", "409a", "83(b)", "clia waiver", "de novo", "anti-dilution", "waiver", "freedom-to-operate",
    "non-binding", "orderly", "status quo", "strategic sale", "inflection", "trademark", "landscape",
    "conversion", "undated", "ratification", "fully executed", "validly issued", "ciiaa", "three-year",
    "single", "moderate-complexity", "expected at this stage", "post-clearance milestone", "design freeze",
    "unanimous written consent", "exercised", "investigator", "state notice", "seven", "four", "nine", "16",
    "13", "3 letters of intent", "post-clearance", "letters of intent", "series a",
}


def _generation_files():
    for d in GENERATION_DIRS:
        base = ROOT / d
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if p.is_file() and p.suffix in TEXT_EXTS and "__pycache__" not in p.parts:
                rel = p.relative_to(ROOT).as_posix()
                if rel not in EVAL_MODULES:
                    yield rel, p.read_text(encoding="utf-8", errors="replace")


def test_generation_never_references_test_data():
    bad = []
    for rel, text in _generation_files():
        for needle in ("tests/fixtures", "tests\\fixtures", "tests/golden", "golden_findings", "style_guide.json"):
            if needle in text:
                bad.append(f"{rel}: {needle}")
    assert not bad, "generation code references evaluation data:\n" + "\n".join(bad)


def test_full_text_style_guide_is_gone():
    assert not (ROOT / "reference/style_guide.json").exists()


def test_generation_modules_do_not_import_eval_code():
    bad = []
    for rel, text in _generation_files():
        if not rel.endswith(".py") or rel == "app/main.py":
            continue  # main.py serves the eval endpoint and imports it lazily there
        for node in ast.walk(ast.parse(text)):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
            if any(n in EVAL_IMPORT_NAMES or n.startswith("eval.") for n in names):
                bad.append(f"{rel}: imports {names}")
    assert not bad, "\n".join(bad)


def _distinctive_values() -> set[str]:
    data = json.loads(GOLDEN.read_text(encoding="utf-8"))
    out = set()
    for f in data["findings"]:
        for v in f["key_values"]:
            v = v.strip()
            if v.lower() in GENERIC:
                continue
            digits = re.sub(r"\D", "", v)
            if digits and (len(digits) >= 4 or re.search(r"\d\.\d", v)) and not re.fullmatch(r"(19|20)\d\d", digits):
                out.add(v)
            elif not digits and re.search(r"[A-Z]", v) and len(v) >= 3:
                out.add(v)
        # Proper names in the finding text (people, companies, products).
        for name in re.findall(r"\b[A-Z][a-z]+(?:[A-Z][a-zA-Z]+)+\b|\b[A-Z]{3,}[a-z]*\b|\b[A-Z][a-z]{3,} [A-Z][a-z]{3,}\b",
                               f["finding"]):
            out.add(name)
    generic_caps = {"FDA", "NIH", "OTP", "OTPs", "EBITDA", "TAM", "SAM", "SOM", "CSO", "CTO", "CEO", "LOI", "LOIs",
                    "MOU", "PCT", "USPTO", "CLIA", "FTO", "IRB", "SOP", "FD", "PO", "POs", "NDA", "CMS",
                    "Seed", "Series", "Medicare", "Medicaid", "Delaware", "Form", "Carta", "Section",
                    "Year", "The Company", "Company", "Team", "June", "July", "August", "September",
                    "October", "November", "December", "January", "February", "March", "April", "May",
                    # generic business/legal vocabulary that happens to occur in the findings
                    "NSF", "LLC", "CFR", "MedTech", "Planned Series", "Product Development"}
    return {v for v in out if v not in generic_caps and v.lower() not in GENERIC}


@pytest.mark.skipif(not GOLDEN.exists(), reason="local-only evaluation fixture not present")
def test_no_golden_values_in_generation_files():
    values = _distinctive_values()
    hits = []
    for rel, text in _generation_files():
        low = text.lower()
        for v in values:
            if re.search(r"\d", v):
                if re.search(rf"(?<![\d.,]){re.escape(v)}(?![\d,])", text):
                    hits.append(f"{rel}: {v}")
            elif re.search(rf"\b{re.escape(v.lower())}\b", low):
                hits.append(f"{rel}: {v}")
    assert not hits, "answer-key values found in generation files:\n" + "\n".join(sorted(hits))
