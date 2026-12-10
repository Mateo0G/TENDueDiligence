"""Stage 2, last step: the verification pass (app/verify.py) -- false
"missing document" claims, required facts not stated, contradictions with
the fact store, forbidden wording -- corrected paragraph by paragraph.
Never blocks compile: on its last attempt a failure is logged and the
draft is left as drafted."""
from app import pipeline, repo, verify
from app.tasks.registry import register


@register("absence_check")
def run_absence_check(task: dict) -> dict:
    payload = task["payload"]
    job_id = payload["job_id"]
    name = pipeline.company_names(job_id, payload["company_name"])[1]
    try:
        return verify.run(job_id, name)
    except Exception as exc:
        if task["attempts"] + 1 < repo.MAX_TASK_ATTEMPTS:
            raise
        # Leave a visible trace (GET /jobs/{id}/verification-log).
        import json
        import traceback
        from app import storage
        storage.put_bytes(verify.log_key(job_id), json.dumps(
            {"failed": True, "error": f"{type(exc).__name__}: {exc}"[:1000],
             "traceback": traceback.format_exc()[-3000:]}, indent=1).encode("utf-8"),
            content_type="application/json")
        return {"failed": True, "error": str(exc)[:300]}
