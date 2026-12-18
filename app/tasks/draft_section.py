"""Stage 2 task handler: draft one or more subsections of one report via
Claude and persist them to report_sections, per app/sections_spec.py.

With DRAFT_BATCH on (the default) the request goes to the Message Batches
API at half price: the task submits it and defers itself; each later run
checks the batch and, once it has ended, persists the output. A request
that failed, or a batch still running after BATCH_MAX_WAIT_SECONDS, is
drafted immediately instead -- batching can delay a part, never lose it.

Never fails permanently: on the last attempt an error leaves visible
placeholders for its sections and the task completes, so the summary
parts, compile and the rest of the pipeline still run (one failed part
used to leave everything downstream pending forever).

A batched answer that is incomplete (stopped early, subsections missing)
is replaced by an immediate draft in the same attempt: a retry would only
collect the same answer from the same batch again.
"""
import logging
import time

from app import claude_client, pipeline, repo
from app.claude_client import draft_section as call_claude
from app.reading import BATCH_MAX_WAIT_SECONDS, BATCH_POLL_SECONDS
from app.sections_spec import SPEC_BY_TASK_KEY
from app.tasks.registry import TaskDeferred, register

log = logging.getLogger("draft_section")


def _batched_output(batch: dict, purpose: str, final_attempt: bool):
    """The batch's output once it has ended; defers while it runs; None
    when it failed or took too long (draft immediately)."""
    status = claude_client.batch_status(batch["id"])
    if status == "ended":
        return claude_client.batch_drafting_output(batch["id"], purpose)
    if time.time() - batch["submitted"] <= BATCH_MAX_WAIT_SECONDS and not final_attempt:
        raise TaskDeferred(BATCH_POLL_SECONDS, reason=f"drafting batch {batch['id']} {status}")
    log.warning("drafting batch %s still %s; drafting immediately", batch["id"], status)
    claude_client.cancel_batch(batch["id"])
    return None


@register("draft_section")
def run_draft_section(task: dict) -> dict:
    payload = task["payload"]
    job_id = payload["job_id"]
    # The name the report prints comes from the documents (Key Facts), not the job's label.
    company_name = pipeline.company_names(job_id, payload["company_name"])[1]
    spec = SPEC_BY_TASK_KEY.get(payload["task_key"])
    if spec is None:
        raise RuntimeError(
            f"unknown drafting task {payload['task_key']!r} -- this job was started on an older report "
            f"structure; use Restart Stage 2"
        )
    final_attempt = task["attempts"] + 1 >= repo.MAX_TASK_ATTEMPTS
    purpose = f"draft:{spec.task_key}"
    batch = payload.get("batch")
    try:
        output = _batched_output(batch, purpose, final_attempt) if batch else None
        from_batch = output is not None
        if output is None:
            inputs = pipeline.build_drafting_inputs(job_id, company_name, spec)
            if claude_client.DRAFT_BATCH and not batch and not final_attempt:
                batch_id = claude_client.submit_drafting_batch(spec, company_name, purpose=purpose, **inputs)
                raise TaskDeferred(BATCH_POLL_SECONDS, {**payload, "batch": {"id": batch_id,
                                                                             "submitted": time.time()}},
                                   reason=f"draft submitted as batch {batch_id}")
            output = call_claude(spec, company_name, **inputs)
        try:
            persisted = pipeline.persist_drafting_output(job_id, company_name, spec, output, task["id"],
                                                         final_attempt and not from_batch)
        except Exception as exc:
            if not from_batch:
                raise
            # An incomplete batched answer: a retry would collect the same
            # answer again, so draft immediately now instead.
            log.warning("batched draft for %s unusable (%s); drafting immediately", spec.task_key, exc)
            output = call_claude(spec, company_name, **pipeline.build_drafting_inputs(job_id, company_name, spec))
            persisted = pipeline.persist_drafting_output(job_id, company_name, spec, output, task["id"],
                                                         final_attempt)
    except TaskDeferred:
        raise
    except Exception as exc:
        if not final_attempt:
            raise
        pipeline.persist_failed_draft(job_id, company_name, spec, str(exc), task["id"])
        return {"failed": True, "error": str(exc)[:300]}
    return {"persisted_sections": persisted, "batch": (batch or {}).get("id")}
