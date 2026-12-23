"""Guard: the base prompts, outline, calibration rules, schemas and
required metrics are industry-neutral. Industry terms belong only in
config/industry_modules/, switched on by the company's own documents."""
import json
import re

import yaml

from app import claude_client, industry_modules, models, pipeline, profile, required_metrics, sections_spec
from app import summary_sources

HEALTH = re.compile(
    r"\bfda\b|510\(k\)|\bclia\b|reimburs|clinical|\bpatients?\b|specimen|hospital|\bpayers?\b|\bcpt\b|\birb\b|"
    r"13485|de novo|\bpma\b|clearance|diagnostic|\bassays?\b|point.of.care|physician|provider survey|21 cfr|"
    r"\bhipaa\b|\bkols?\b|whole blood|plasma|\blod\b|\bpre.?sub", re.I)
MED = "medical_devices_diagnostics"


def _hits(text: str) -> list[str]:
    return [text[max(0, m.start() - 40): m.end() + 20] for m in HEALTH.finditer(text)]


def test_base_prompts_are_industry_neutral():
    for name in ("READ_SYSTEM_PROMPT", "KEY_FACTS_SYSTEM_PROMPT", "RESEARCH_GATHER_SYSTEM", "RESEARCH_WRITE_SYSTEM",
                 "SYSTEM_PROMPT", "CALIBRATION_GUIDE", "QA_SYSTEM_PROMPT", "FAMILIES_SYSTEM",
                 "GAP_ANALYSIS_SYSTEM_PROMPT", "MITIGATION_SYSTEM_PROMPT"):
        assert not _hits(getattr(claude_client, name)), name
    for topic, calls, brief in claude_client.RESEARCH_TOPICS:
        for text in [brief] + [c[0] for c in calls]:
            assert not _hits(text), topic
    assert not _hits(summary_sources.INSTRUCTION)
    for text in pipeline._REQUIRED_FACT_REPORTS.values():
        assert not _hits(text)


def test_base_outline_is_industry_neutral():
    for r in sections_spec.REPORTS:
        assert not _hits(r.title + " " + r.header), r.key
        for s in r.subs:
            assert not _hits(s.title + " " + s.guidance), (r.key, s.key, _hits(s.title + " " + s.guidance))
    for spec in sections_spec.SECTION_SPECS:
        assert not _hits(spec.instruction), spec.task_key


def test_schemas_and_base_metrics_are_industry_neutral():
    for cls in (models.FactCardOutput, models.KeyFactsOutput, models.DraftingOutput):
        assert not _hits(json.dumps(cls.model_json_schema())), cls.__name__
    base = yaml.safe_load(required_metrics.PATH.read_text(encoding="utf-8"))
    for report, ms in base.items():
        for m in ms:
            assert not _hits(m["label"] + " " + (m.get("ledger") or "")), (report, m["id"])


def test_module_restores_its_outline_metrics_and_rules():
    base = sections_spec.reports_for(())
    med = sections_spec.reports_for((MED,))
    assert base["regulatory"].sub("path").title == "Manufacturing and Quality Compliance"
    assert med["regulatory"].sub("path").title == "Regulatory Path"
    assert "510(k)" in med["regulatory"].sub("path").guidance
    assert med["commercial"].sub("customer_input").title == "Provider Survey and Customer Input"
    # Keys and order never change, so compile and the TOC are the same.
    assert [d.section_key for d in sections_spec.section_defs("X", (MED,))] == \
           [d.section_key for d in sections_spec.section_defs("X")]
    ids = [m["id"] for m in required_metrics.metrics_for("commercial")]
    assert "billing" not in ids
    med_ms = {m["id"]: m for m in required_metrics.metrics_for("commercial", (MED,))}
    assert "billing" in med_ms and "patients" in med_ms["universe"]["ledger"]
    assert len([m for m in required_metrics.metrics_for("commercial", (MED,)) if m["id"] == "universe"]) == 1
    assert "billing code" in industry_modules.calibration((MED,))
    assert industry_modules.calibration(()) == ""
    assert "CPT" in industry_modules.research("market", (MED,))
    assert industry_modules.research("market", ()) == ""


def test_active_modules_come_from_the_job_profile_only():
    assert industry_modules.active(None) == ()
    assert industry_modules.active({"profile": {"modules": []}}) == ()
    assert industry_modules.active({"profile": {"modules": [{"name": MED}]}}) == (MED,)
    assert industry_modules.active({"profile": {"modules": [{"name": "no_such_module"}]}}) == ()


class _Pick:
    def __init__(self, name, evidence):
        self.name, self.evidence = name, evidence


class _Profile:
    def __init__(self, modules):
        self.industry, self.business_model, self.stage = "consumer goods", "retail", "growth"
        self.regulated_by, self.modules = [], modules


DEVICE_TEXT = ("Our point-of-care immunoassay is an in vitro diagnostic; we plan a 510(k) with a predicate device "
               "and run design controls under ISO 13485. CLIA waiver to follow.")
CANDY_TEXT = "Premium gummy candy sold in boutiques and online. The FDA regulates food labeling; we follow it."


def test_profile_needs_the_model_pick_and_the_documents_keywords(monkeypatch):
    pick = _Profile([_Pick(MED, "deck p.3")])
    monkeypatch.setattr(profile.claude_client, "company_profile", lambda *a, **k: pick)
    assert [m["name"] for m in profile.build("Co", DEVICE_TEXT)["modules"]] == [MED]
    # A model pick the company's own documents don't support is rejected.
    p = profile.build("Co", CANDY_TEXT)
    assert p["modules"] == [] and p["rejected_modules"][0]["name"] == MED
    monkeypatch.setattr(profile.claude_client, "company_profile", lambda *a, **k: _Profile([]))
    assert profile.build("Co", DEVICE_TEXT)["modules"] == []


def test_profile_falls_back_to_keywords(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("api down")
    monkeypatch.setattr(profile.claude_client, "company_profile", boom)
    assert [m["name"] for m in profile.build("Co", DEVICE_TEXT)["modules"]] == [MED]
    assert profile.build("Co", CANDY_TEXT)["modules"] == []


def test_layout_reference_drops_lines_of_inactive_industries():
    from app import reference_report
    sk = reference_report._skeleton()
    for h1, subs in sk.items():
        if not isinstance(subs, dict):
            continue
        titles = {sub.style_h2: sub.title.format(company="X") for r in sections_spec.REPORTS
                  if r.style_h1 == h1 for sub in r.subs if sub.key != "_intro"}
        h2s = [h2 for h2 in subs if h2 == "_intro" or h2 in titles]   # the parts this outline uses
        base = reference_report.style_excerpt(h1, h2s, industry_modules.inactive_terms(()), titles)
        assert not _hits(base), (h1, _hits(base))
        assert "{company}" not in base
    med = reference_report.style_excerpt("Commercial and Marketing Report", ["Business and Revenue Models"],
                                         industry_modules.inactive_terms((MED,)))
    assert "Pricing and reimbursement" in med


def test_length_follows_the_evidence():
    from app.sections_spec import SPEC_BY_TASK_KEY as S
    thin = [{"digest": {"tags": ["corporate"]}}]
    rich = [{"digest": {"tags": ["corporate", "contracts", "financial", "commercial"]}}] * 120
    assert pipeline._factor(thin, S["corp_legal"]) == 0.17           # document review: near the floor
    assert pipeline._factor(thin, S["competition_1"]) == 0.31        # research-driven: room size
    assert pipeline._factor(thin, S["financial_1"]) == 0.35
    for key in ("corp_legal", "financial_1", "competition_1", "commercial_1", "contracts_1"):
        assert pipeline._factor(rich, S[key]) == 1.0                 # a large room keeps the full length
    report = sections_spec.REPORT_BY_KEY["corp_legal"]
    assert pipeline.target_words(S["corp_legal"], 0.17) < 0.25 * pipeline.target_words(S["corp_legal"], 1.0)
    assert all(pipeline.sub_words(report, s.key, 0.01) >= 80 for s in report.subs
               if pipeline.sub_words(report, s.key))
