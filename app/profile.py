"""Company profile (once per job, stored in jobs.profile): industry,
business model, stage, who regulates it, and the optional industry modules
(config/industry_modules/) its own documents switch on, with the evidence
for each choice.

A module is switched on only when the reading model picks it, citing the
documents, AND enough of the module's own keywords appear in the company's
materials -- so a passing mention can't turn a confectioner's report into
a medical-device report. If the model call fails, the keywords alone
decide, at a higher threshold.
"""
import logging

from app import claude_client, evidence, industry_config, industry_modules, repo

log = logging.getLogger(__name__)
CONTEXT_CHARS = 40_000


def build(company_name: str, context: str) -> dict:
    cat = industry_modules.catalog()
    hits = {n: industry_modules.keyword_hits(n, context) for n in cat}
    try:
        p = claude_client.company_profile(company_name, context[:CONTEXT_CHARS],
                                          {n: " ".join(str(c.get("description") or c["label"]).split())
                                           for n, c in cat.items()})
        picked = {m.name: m.evidence for m in p.modules if m.name in cat}
        modules = [{"name": n, "evidence": picked[n][:400], "keyword_hits": hits[n]}
                   for n in cat if n in picked and hits[n] >= int(cat[n].get("confirm_hits", 2))]
        rejected = [{"name": n, "evidence": picked[n][:400], "keyword_hits": hits[n]}
                    for n in cat if n in picked and hits[n] < int(cat[n].get("confirm_hits", 2))]
        return {"industry": p.industry, "business_model": p.business_model, "stage": p.stage,
                "regulated_by": p.regulated_by, "modules": modules, "rejected_modules": rejected,
                "keyword_hits": hits, "method": "model"}
    except Exception as exc:
        log.warning("company profile call failed, using keywords: %s", exc)
        found = industry_config.detect(context)
        modules = [{"name": n, "evidence": f"{hits[n]} module keywords in the company's documents",
                    "keyword_hits": hits[n]}
                   for n in cat if hits[n] >= int(cat[n].get("min_hits", 4))]
        return {"industry": found[0]["label"] if found else "", "business_model": "", "stage": "",
                "regulated_by": [], "modules": modules, "keyword_hits": hits, "method": "keywords",
                "error": str(exc)[:300]}


def get_or_build(job_id, company_name: str, context: str | None = None) -> dict:
    """The job's stored profile, built and stored on first use. Concurrent
    tasks may both build one; the first stored wins and both use it."""
    job = repo.get_job(job_id) or {}
    if job.get("profile"):
        return job["profile"]
    profile = build(company_name, context if context is not None else evidence.research_context(job_id))
    stored = repo.set_job_profile_if_unset(job_id, profile)
    log.info("profile %s: %s, modules %s", job_id, stored.get("industry"),
             [m["name"] for m in stored.get("modules") or []])
    return stored
