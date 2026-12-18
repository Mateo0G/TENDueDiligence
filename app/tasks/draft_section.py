"""Stage 2 task handler: draft one or more subsections of one report via
Claude and persist them to report_sections, per app/sections_spec.py.

With DRAFT_BATCH on (the default) the request goes to the Message Batches
API at half price: the task submits it and defers itself; each later run
checks the batch and, once it has ended, persists the output. A request
that failed, or a batch still running after BATCH_MAX_WAIT_SECONDS, is
drafted immediately instead -- batching can delay a part, never lose it.

Batches are staggered (app/batch_probe.py): warm_cache sends a few probe
parts as one batch and, when they read the prompt cache, every other
independent part as one shared batch; each part's task collects its own
answer from it. Otherwise the parts are drafted immediately (a batched
cache miss costs more than an immediate call that hits). The summary parts
that read other parts are batched one by one when the probes hit.

A batched answer that is incomplete (stopped early, subsections missing)
is replaced by an immediate draft in the same attempt: a retry would only
collect the same answer from the same batch again.

Never fails permanently: on the last attempt an error leaves visible
placeholders for its sections and the task completes, so the summary
parts, compile and the rest of the pipeline still run (one failed part
used to leave everything downstream pending forever).
"""
import logging
import time

from app import batch_probe, claude_client, pipeline, repo
from app.claude_client import draft_section as call_claude
from app.reading import BATCH_MAX_WAIT_SECONDS, BATCH_POLL_SECONDS
from app.sections_spec import SPEC_BY_TASK_KEY
from app.tasks.registry import TaskDeferred, register

log = logging.getLogger("draft_section")


def _batched_output(job_id, task_key: str, batch: dict, purpose: str, final_attempt: bool):
    """The batch's output once it has ended; defers while it runs; None
    when it failed or took too long (draft immediately)."""
    status = claude_client.batch_status(batch["id"])
    if status == "ended":
        if batch.get("custom_id"):  # a shared batch: never collect the same answer twice
            batch_probe.drop_group(job_id, task_key)
        output, _hit = claude_client.batch_drafting_output(batch["id"], purpose, batch.get("custom_id"))
        return output
    if time.time() - batch["submitted"] <= BATCH_MAX_WAIT_SECONDS and not final_attempt:
        raise TaskDeferred(BATCH_POLL_SECONDS, {"batch": batch}, reason=f"drafting batch {batch['id']} {status}")
    log.warning("drafting batch %s still %s; drafting immediately", batch["id"], status)
    if batch.get("custom_id"):  # a shared batch: leave it to the other parts
        batch_probe.drop_group(job_id, task_key)
    else:
        claude_client.cancel_batch(batch["id"])
    return None


def _words(output) -> int:
    """Words a drafting answer wrote (paragraphs, bullets, tables)."""
    n = 0
    for sec in getattr(output, "sections", None) or []:
        for b in sec.blocks:
            parts = [getattr(b, "text", "") or ""] + list(getattr(b, "items", None) or [])
            parts += list(getattr(b, "headers", None) or []) + [c for r in getattr(b, "rows", None) or [] for c in r]
            n += sum(len(p.split()) for p in parts)
    return n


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
    if batch is None and claude_client.DRAFT_BATCH:
        batch = batch_probe.group(job_id, spec.task_key)
    try:
        try:
            output = _batched_output(job_id, spec.task_key, batch, purpose, final_attempt) if batch else None
        except TaskDeferred as d:
            raise TaskDeferred(d.seconds, {**payload, **d.payload}, reason=str(d)) from None
        from_batch = output is not None
        if output is None:
            if (claude_client.DRAFT_BATCH and not batch and not final_attempt and spec.depends_on
                    and batch_probe.state(job_id) == "hit"):
                inputs = pipeline.build_drafting_inputs(job_id, company_name, spec)
                batch_id = claude_client.submit_drafting_batch(spec, company_name, purpose=purpose, **inputs)
                raise TaskDeferred(BATCH_POLL_SECONDS, {**payload, "batch": {"id": batch_id,
                                                                             "submitted": time.time()}},
                                   reason=f"draft submitted as batch {batch_id}")
            output = call_claude(spec, company_name, **pipeline.build_drafting_inputs(job_id, company_name, spec))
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
    from app.pipeline import target_words, evidence_factor
    try:
        target = target_words(spec, evidence_factor(job_id, spec))
    except Exception:
        target = None
    return {"persisted_sections": persisted, "batch": (batch or {}).get("id"), "words": _words(output),
            "target_words": target}
