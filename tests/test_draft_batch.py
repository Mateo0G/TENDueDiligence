"""Batch drafting: warm_cache probes the prompt cache with one batch of
probe parts and, on hits, sends every other independent part as one shared
batch; each part's task collects its own answer, and falls back to
immediate drafting when a batch fails, runs too long, or the probes miss."""
import time

import pytest

from app import batch_probe, claude_client, pipeline, rosters, evidence, storage
from app.sections_spec import SECTION_SPECS as SPECS
from app.tasks import draft_section, warm_cache
from app.tasks.registry import TaskDeferred

PROBE = batch_probe.PROBE_KEYS[0]
REST = batch_probe.REST_KEYS[0]
DEPENDENT = next(s.task_key for s in SPECS if s.depends_on)


@pytest.fixture
def calls(monkeypatch):
    log = {"submitted": [], "sync": 0, "persisted": [], "cancelled": 0, "collected": []}
    store = {}
    monkeypatch.setattr(storage, "put_bytes", lambda k, d, content_type=None: store.__setitem__(k, d))
    monkeypatch.setattr(storage, "get_bytes", lambda k: store[k])
    monkeypatch.setattr(storage, "delete", lambda k: store.pop(k, None))
    monkeypatch.setattr(storage, "list_prefix", lambda p: [k for k in store if k.startswith(p)])
    monkeypatch.setattr(pipeline, "company_names", lambda job, name: (name, name))
    monkeypatch.setattr(pipeline, "build_drafting_inputs",
                        lambda job, company, s: {"context": "ctx", "user_content": "u", "target_words": 500})
    monkeypatch.setattr(pipeline, "evidence_factor", lambda job, s: 1.0)
    monkeypatch.setattr(pipeline, "persist_drafting_output",
                        lambda job, company, s, output, task_id, final: log["persisted"].append(output) or 1)

    def submit_one(*a, **k):
        log["submitted"].append("one")
        return "batch_1"

    def submit_group(requests):
        log["submitted"].append(tuple(k for k, _ in requests))
        return f"group_{len(log['submitted'])}"

    def collect(b, p, custom_id=None):
        log["collected"].append((b, custom_id))
        return f"batch-output-{custom_id}", True

    def sync(*a, **k):
        log["sync"] += 1
        return "sync-output"

    monkeypatch.setattr(claude_client, "submit_drafting_batch", submit_one)
    monkeypatch.setattr(claude_client, "submit_drafting_group", submit_group)
    monkeypatch.setattr(claude_client, "build_drafting_request", lambda spec, company, **kw: {"k": spec.task_key})
    monkeypatch.setattr(claude_client, "batch_drafting_output", collect)
    monkeypatch.setattr(claude_client, "batch_status", lambda b: "ended")
    monkeypatch.setattr(draft_section, "call_claude", sync)
    monkeypatch.setattr(claude_client, "cancel_batch", lambda b: log.__setitem__("cancelled", log["cancelled"] + 1))
    monkeypatch.setattr(claude_client, "DRAFT_BATCH", True)
    log["store"] = store
    log["task"] = lambda key, payload=None, attempts=0: {
        "id": "t1", "attempts": attempts,
        "payload": {"job_id": "j", "company_name": "Acme", "task_key": key, **(payload or {})}}
    return log


@pytest.fixture
def warm(calls, monkeypatch):
    monkeypatch.setattr(rosters, "compute_and_store", lambda job: {})
    monkeypatch.setattr(evidence, "store_drafting_context", lambda job: "ctx")
    monkeypatch.setattr(claude_client, "warm_drafting_cache", lambda ctx: None)
    task = {"id": "w", "attempts": 0, "payload": {"job_id": "j", "company_name": "Acme"}}

    def run(hits=None, status="ended"):
        with pytest.raises(TaskDeferred) as d:
            warm_cache.run_warm_cache(task)
        assert calls["submitted"] == [batch_probe.PROBE_KEYS]
        monkeypatch.setattr(claude_client, "batch_status", lambda b: status)
        monkeypatch.setattr(claude_client, "batch_cache_hits", lambda b: hits or {})
        return warm_cache.run_warm_cache({**task, "payload": d.value.payload})
    return run


def test_probe_hits_send_the_rest_as_one_batch(calls, warm):
    out = warm({k: True for k in batch_probe.PROBE_KEYS})
    assert out["probe_state"] == "hit" and calls["submitted"][1] == batch_probe.REST_KEYS
    assert out["warmed"] is True and batch_probe.state("j") == "hit"
    # a probe part and a rest part each collect their own answer from the shared batches
    draft_section.run_draft_section(calls["task"](PROBE))
    draft_section.run_draft_section(calls["task"](REST))
    assert calls["collected"] == [("group_1", PROBE), ("group_2", REST)]
    assert calls["persisted"] == [f"batch-output-{PROBE}", f"batch-output-{REST}"] and calls["sync"] == 0
    # collected once: a retry drafts immediately instead of paying for the same answer again
    assert batch_probe.group("j", PROBE) is None


def test_probe_misses_draft_the_rest_immediately(calls, warm):
    k = batch_probe.PROBE_KEYS
    out = warm({k[0]: True, k[1]: False, k[2]: False})
    assert out["probe_state"] == "miss" and len(calls["submitted"]) == 1
    draft_section.run_draft_section(calls["task"](PROBE))  # its batched answer is still used
    draft_section.run_draft_section(calls["task"](REST))
    draft_section.run_draft_section(calls["task"](DEPENDENT))
    assert calls["persisted"] == [f"batch-output-{PROBE}", "sync-output", "sync-output"]
    assert calls["sync"] == 2 and len(calls["submitted"]) == 1


def test_slow_probe_batch_counts_as_miss(calls, warm, monkeypatch):
    real = time.time
    sent = real()
    monkeypatch.setattr(warm_cache.time, "time", lambda: sent)
    with pytest.raises(TaskDeferred) as d:
        warm_cache.run_warm_cache({"id": "w", "attempts": 0, "payload": {"job_id": "j", "company_name": "Acme"}})
    monkeypatch.setattr(claude_client, "batch_status", lambda b: "in_progress")
    with pytest.raises(TaskDeferred):  # still within the wait
        warm_cache.run_warm_cache({"id": "w", "attempts": 0, "payload": d.value.payload})
    monkeypatch.setattr(warm_cache.time, "time", lambda: sent + batch_probe.MAX_WAIT_SECONDS + 10)
    out = warm_cache.run_warm_cache({"id": "w", "attempts": 0, "payload": d.value.payload})
    assert out["probe_state"] == "miss" and len(calls["submitted"]) == 1


def test_dependent_parts_batch_on_hit(calls, monkeypatch):
    batch_probe.save_state("j", "hit")
    with pytest.raises(TaskDeferred) as d:
        draft_section.run_draft_section(calls["task"](DEPENDENT))
    assert calls["submitted"] == ["one"] and d.value.payload["batch"]["id"] == "batch_1"
    monkeypatch.setattr(claude_client, "batch_status", lambda b: "in_progress")
    with pytest.raises(TaskDeferred) as d2:
        draft_section.run_draft_section(calls["task"](DEPENDENT, d.value.payload))
    assert d2.value.payload["batch"]["id"] == "batch_1"  # keeps waiting on the same batch
    monkeypatch.setattr(claude_client, "batch_status", lambda b: "ended")
    out = draft_section.run_draft_section(calls["task"](DEPENDENT, d.value.payload))
    assert calls["persisted"] == ["batch-output-None"] and out["batch"] == "batch_1" and calls["sync"] == 0


def test_no_decision_or_off_switch_drafts_immediately(calls, monkeypatch):
    draft_section.run_draft_section(calls["task"](DEPENDENT))  # no decision recorded (e.g. a redraft)
    monkeypatch.setattr(claude_client, "DRAFT_BATCH", False)
    batch_probe.save_state("j", "hit")
    draft_section.run_draft_section(calls["task"](DEPENDENT))
    assert calls["submitted"] == [] and calls["sync"] == 2


def test_failed_or_slow_batch_drafts_immediately(calls, monkeypatch):
    monkeypatch.setattr(claude_client, "batch_drafting_output", lambda b, p, c=None: (None, False))
    draft_section.run_draft_section(calls["task"](DEPENDENT, {"batch": {"id": "b", "submitted": time.time()}}))
    assert calls["persisted"] == ["sync-output"]

    monkeypatch.setattr(claude_client, "batch_status", lambda b: "in_progress")
    old = time.time() - draft_section.BATCH_MAX_WAIT_SECONDS - 10
    draft_section.run_draft_section(calls["task"](DEPENDENT, {"batch": {"id": "b", "submitted": old}}))
    assert calls["cancelled"] == 1 and calls["persisted"][-1] == "sync-output"
    # a part of a shared batch that runs too long leaves the batch to the others
    draft_section.run_draft_section(calls["task"](REST, {"batch": {"id": "g", "submitted": old, "custom_id": REST}}))
    assert calls["cancelled"] == 1


def test_incomplete_batched_answer_is_redrafted_in_the_same_attempt(calls, monkeypatch):
    finals = []

    def persist(job, company, s, output, task_id, final):
        finals.append(final)
        if output.startswith("batch-output"):
            raise RuntimeError("missing sections ['ip.dates']")
        calls["persisted"].append(output)
        return 1

    monkeypatch.setattr(pipeline, "persist_drafting_output", persist)
    draft_section.run_draft_section(calls["task"](DEPENDENT, {"batch": {"id": "b", "submitted": time.time()}}))
    assert calls["persisted"] == ["sync-output"] and calls["sync"] == 1
    assert finals == [False, False]  # the batched answer never writes placeholders


def test_clear_removes_every_record(calls):
    batch_probe.save_state("j", "hit")
    batch_probe.save_group("j", batch_probe.REST_KEYS, "g", 0.0)
    batch_probe.clear("j")
    assert batch_probe.state("j") == "unknown" and not calls["store"]


def test_length_budget_is_restated_last():
    text = pipeline.length_budget([("a.x", 400), ("a.y", 250)])
    assert "At most 650 words" in text and '"a.x" 400' in text
    assert pipeline.length_budget([]) == ""
