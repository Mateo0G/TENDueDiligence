"""Stage 2 task: build the job's Key Facts sheet from the evidence pack (the
digest of every unique document), so all drafting calls state the same
round size, valuation, dates, people and product description, and resolve
conflicting sources the same way. Never blocks drafting: on its last
attempt a failure stores an error marker and drafting proceeds from the
evidence pack directly.
"""
from app import claude_client, date_lines, evidence, ledger, pipeline, profile, repo, structured, supersession
from app.tasks.registry import register


@register("key_facts")
def run_key_facts(task: dict) -> dict:
    payload = task["payload"]
    job_id = payload["job_id"]
    name = pipeline.company_names(job_id, payload["company_name"])[1]
    # The company profile and its industry modules (shared with research;
    # whichever task gets there first stores it). Drafting reads it.
    try:
        prof = profile.get_or_build(job_id, name)
    except Exception as exc:
        prof = {"error": str(exc)[:300]}
    # Documents whose own date line is blank (shown as undated, never
    # dated from their file name).
    try:
        blank_dates = date_lines.mark(job_id)
    except Exception as exc:
        blank_dates = {"error": str(exc)[:300]}
    # Current vs superseded versions first (metadata only), so everything
    # after -- spreadsheet facts, Key Facts, the pack -- uses current ones.
    try:
        families = supersession.run(job_id, name)
    except Exception as exc:
        families = {"error": str(exc)[:300]}
    # Spreadsheet facts in code: cap table, scenarios, rounds, grants.
    try:
        facts = structured.compute(job_id)
    except Exception as exc:
        facts = {"facts": [], "error": str(exc)[:300]}
    # Fact ledger (values across documents, resolved by authority then
    # date) and the issue tracker; stored with the spreadsheet facts.
    legal, short = pipeline.company_names(job_id, payload["company_name"])
    try:
        facts["ledger"] = ledger.build(job_id, short, [legal, short])
    except Exception as exc:
        facts["ledger"] = {"error": str(exc)[:300]}
    repo.set_job_structured_facts(job_id, facts)
    try:
        name = pipeline.company_names(job_id, payload["company_name"])[1]
        result = claude_client.extract_key_facts(
            name, structured.render(facts) + "\n\n" + ledger.render(facts.get("ledger")) + "\n\n"
            + evidence.build_pack(job_id))
    except Exception as exc:
        if task["attempts"] + 1 < repo.MAX_TASK_ATTEMPTS:
            raise
        repo.set_job_key_facts(job_id, {"error": str(exc)[:500]})
        return {"fallback": True}
    sheet = structured.pin_computed(result.model_dump(), facts)
    repo.set_job_key_facts(job_id, sheet)
    return {"profile_modules": [m["name"] for m in prof.get("modules") or []], "families": families, "blank_date_lines": blank_dates, "spreadsheet_facts": len(facts.get("facts") or []),
            "ledger": (facts.get("ledger") or {}).get("counts") or (facts.get("ledger") or {}).get("error"),
            "facts": len(result.facts), "conflicts": len(result.conflicts),
            "missing_documents": len(result.missing_documents),
            "dropped_derived": sheet.get("dropped_derived") or []}
