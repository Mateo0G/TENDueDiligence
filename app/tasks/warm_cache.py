"""Stage 2 task: freeze the job's shared drafting prefix (Key Facts +
research memo + evidence pack) in storage, write it to the prompt cache
once before the drafting wave starts, and (with batch drafting on) decide
whether the wave goes out as a batch -- see app/batch_probe.py.

A cache entry only exists once a request that wrote it has started
responding, so 21 drafting calls launched together would otherwise each
pay to write the same prefix. With this, they all read it at a tenth of
the input price. Never blocks drafting: if the warm-up or the probes fail,
the parts are drafted immediately (the first calls write the cache
themselves).

Runs in two phases: the first run prepares, warms and sends the probe
batch, then defers; later runs wait for the probe batch, decide, and send
the shared batch for the other parts when the probes read the cache.
"""
import logging
import time

from app import batch_probe, claude_client, evidence, pipeline, repo, rosters
from app.reading import BATCH_POLL_SECONDS
from app.sections_spec import SPEC_BY_TASK_KEY
from app.tasks.registry import TaskDeferred, register

log = logging.getLogger("warm_cache")


def _requests(job_id, company: str, keys) -> list[tuple[str, dict]]:
    out = []
    for k in keys:
        spec = SPEC_BY_TASK_KEY[k]
        out.append((k, claude_client.build_drafting_request(
            spec, company, **pipeline.build_drafting_inputs(job_id, company, spec))))
    return out


def _send_probes(job_id, company: str) -> dict | None:
    try:
        batch_id = claude_client.submit_drafting_group(_requests(job_id, company, batch_probe.PROBE_KEYS))
    except Exception as exc:
        log.warning("probe batch not sent (%s); drafting immediately", exc)
        batch_probe.save_state(job_id, "miss", reason=f"probe batch not sent: {str(exc)[:200]}")
        return None
    submitted = time.time()
    batch_probe.save_group(job_id, batch_probe.PROBE_KEYS, batch_id, submitted)
    return {"id": batch_id, "submitted": submitted}


def _decide(job_id, company: str, probe: dict, final_attempt: bool) -> dict:
    status = claude_client.batch_status(probe["id"])
    if status == "ended":
        hits = claude_client.batch_cache_hits(probe["id"])
    elif time.time() - probe["submitted"] <= batch_probe.MAX_WAIT_SECONDS and not final_attempt:
        raise TaskDeferred(BATCH_POLL_SECONDS, reason=f"probe batch {probe['id']} {status}")
    else:  # too slow: the probe parts collect what they can, or draft immediately
        log.warning("probe batch %s still %s; drafting the other parts immediately", probe["id"], status)
        hits = {}
    state = batch_probe.decide(hits)
    rest = None
    if state == "hit" and batch_probe.REST_KEYS:
        try:
            rest = claude_client.submit_drafting_group(_requests(job_id, company, batch_probe.REST_KEYS))
            batch_probe.save_group(job_id, batch_probe.REST_KEYS, rest, time.time())
        except Exception as exc:
            log.warning("shared drafting batch not sent (%s); drafting immediately", exc)
            state = "miss"
    batch_probe.save_state(job_id, state, probe_hits=hits, rest_batch=rest)
    return {"probe_state": state, "probe_hits": hits, "rest_batch": rest}


@register("warm_cache")
def run_warm_cache(task: dict) -> dict:
    payload = task["payload"]
    job_id = payload["job_id"]
    final_attempt = task["attempts"] + 1 >= repo.MAX_TASK_ATTEMPTS
    if "probe" in payload:  # second phase: the probe batch is out
        company = pipeline.company_names(job_id, payload["company_name"])[1]
        return {**payload.get("result", {}), **_decide(job_id, company, payload["probe"], final_attempt)}

    # Rosters need the research memo (competitors) -- both are done by now.
    try:
        roster_counts = rosters.compute_and_store(job_id)
    except Exception as exc:
        roster_counts = {"error": str(exc)[:300]}
    batch_probe.clear(job_id)  # this run decides afresh
    context = evidence.store_drafting_context(job_id)
    try:
        claude_client.warm_drafting_cache(context)
    except Exception as exc:
        if not final_attempt:
            raise
        return {"context_chars": len(context), "warmed": False, "error": str(exc)[:300], "rosters": roster_counts}
    result = {"context_chars": len(context), "warmed": True, "rosters": roster_counts}
    if not claude_client.DRAFT_BATCH:
        return result
    company = pipeline.company_names(job_id, payload["company_name"])[1]
    probe = _send_probes(job_id, company)
    if probe is None:
        return {**result, "probe_state": "miss"}
    raise TaskDeferred(BATCH_POLL_SECONDS, {**payload, "probe": probe, "result": result},
                       reason=f"probe batch {probe['id']} sent")
