"""Drafting through the Message Batches API: submit and defer, collect,
fall back to immediate drafting when a batch fails or runs too long;
staggered batches (probe parts first, the rest follow the probes)."""
import time

import pytest

from app import batch_probe, claude_client, pipeline, repo, storage
from app.sections_spec import SECTION_SPECS as SPECS
from app.tasks import draft_section
from app.tasks.registry import TaskDeferred


@pytest.fixture
def calls(monkeypatch):
    log = {"submitted": 0, "sync": 0, "persisted": [], "cancelled": 0}
    spec = next(s for s in SPECS if s.task_key == batch_probe.PROBE_KEYS[0])
    store = {}
    monkeypatch.setattr(storage, "put_bytes", lambda k, d, content_type=None: store.__setitem__(k, d))
    monkeypatch.setattr(storage, "get_bytes", lambda k: store[k])
    monkeypatch.setattr(storage, "delete", lambda k: store.pop(k, None))
    log["store"] = store
    monkeypatch.setattr(pipeline, "company_names", lambda job, name: (name, name))
    monkeypatch.setattr(pipeline, "build_drafting_inputs",
                        lambda job, company, s: {"context": "ctx", "user_content": "u", "target_words": 500})
    monkeypatch.setattr(pipeline, "persist_drafting_output",
                        lambda job, company, s, output, task_id, final: log["persisted"].append(output) or 1)

    def submit(*a, **k):
        log["submitted"] += 1
        return "batch_1"

    def sync(*a, **k):
        log["sync"] += 1
        return "sync-output"

    monkeypatch.setattr(claude_client, "submit_drafting_batch", submit)
    monkeypatch.setattr(draft_section, "call_claude", sync)
    monkeypatch.setattr(claude_client, "cancel_batch", lambda b: log.__setitem__("cancelled", log["cancelled"] + 1))
    monkeypatch.setattr(claude_client, "DRAFT_BATCH", True)
    log["task"] = lambda payload=None, attempts=0, key=spec.task_key: {
        "id": "t1", "attempts": attempts,
        "payload": {"job_id": "j", "company_name": "Acme", "task_key": key, **(payload or {})}}
    return log


def test_submits_then_collects(calls, monkeypatch):
    with pytest.raises(TaskDeferred) as d:
        draft_section.run_draft_section(calls["task"]())
    assert calls["submitted"] == 1 and calls["sync"] == 0
    batch = d.value.payload["batch"]
    assert batch["id"] == "batch_1"

    monkeypatch.setattr(claude_client, "batch_status", lambda b: "in_progress")
    with pytest.raises(TaskDeferred) as d2:
        draft_section.run_draft_section(calls["task"]({"batch": batch}))
    assert d2.value.payload is None  # keeps the payload, just waits

    monkeypatch.setattr(claude_client, "batch_status", lambda b: "ended")
    monkeypatch.setattr(claude_client, "batch_drafting_output", lambda b, p: ("batch-output", True))
    out = draft_section.run_draft_section(calls["task"]({"batch": batch}))
    assert calls["persisted"] == ["batch-output"] and out["batch"] == "batch_1"
    assert calls["submitted"] == 1 and calls["sync"] == 0


def test_failed_or_slow_batch_drafts_immediately(calls, monkeypatch):
    monkeypatch.setattr(claude_client, "batch_status", lambda b: "ended")
    monkeypatch.setattr(claude_client, "batch_drafting_output", lambda b, p: (None, False))
    draft_section.run_draft_section(calls["task"]({"batch": {"id": "b", "submitted": time.time()}}))
    assert calls["persisted"] == ["sync-output"] and calls["submitted"] == 0

    monkeypatch.setattr(claude_client, "batch_status", lambda b: "in_progress")
    old = time.time() - draft_section.BATCH_MAX_WAIT_SECONDS - 10
    draft_section.run_draft_section(calls["task"]({"batch": {"id": "b", "submitted": old}}))
    assert calls["cancelled"] == 1 and calls["persisted"][-1] == "sync-output"


def test_off_switch_and_final_attempt_draft_immediately(calls, monkeypatch):
    monkeypatch.setattr(claude_client, "DRAFT_BATCH", False)
    draft_section.run_draft_section(calls["task"]())
    monkeypatch.setattr(claude_client, "DRAFT_BATCH", True)
    draft_section.run_draft_section(calls["task"](attempts=repo.MAX_TASK_ATTEMPTS - 1))
    assert calls["submitted"] == 0 and calls["sync"] == 2


def test_incomplete_batched_answer_is_redrafted_in_the_same_attempt(calls, monkeypatch):
    monkeypatch.setattr(claude_client, "batch_status", lambda b: "ended")
    monkeypatch.setattr(claude_client, "batch_drafting_output", lambda b, p: ("short-batch-output", True))
    finals = []

    def persist(job, company, s, output, task_id, final):
        finals.append(final)
        if output == "short-batch-output":
            raise RuntimeError("missing sections ['ip.dates']")
        calls["persisted"].append(output)
        return 1

    monkeypatch.setattr(pipeline, "persist_drafting_output", persist)
    draft_section.run_draft_section(calls["task"]({"batch": {"id": "b", "submitted": time.time()}}))
    assert calls["persisted"] == ["sync-output"] and calls["sync"] == 1
    assert finals == [False, False]  # the batched answer never writes placeholders


NON_PROBE = next(s.task_key for s in SPECS if not s.depends_on and not batch_probe.is_probe(s.task_key))


def _collect(calls, monkeypatch, key, hit):
    monkeypatch.setattr(claude_client, "batch_status", lambda b: "ended")
    monkeypatch.setattr(claude_client, "batch_drafting_output", lambda b, p: ("out", hit))
    draft_section.run_draft_section(calls["task"]({"batch": {"id": "b", "submitted": time.time()}}, key=key))


def test_other_parts_wait_for_the_probes(calls):
    with pytest.raises(TaskDeferred) as d:
        draft_section.run_draft_section(calls["task"](key=NON_PROBE))
    assert calls["submitted"] == 0 and calls["sync"] == 0
    since = d.value.payload["probe_wait_since"]
    # still waiting: the original start time is kept
    with pytest.raises(TaskDeferred) as d2:
        draft_section.run_draft_section(calls["task"](d.value.payload, key=NON_PROBE))
    assert d2.value.payload["probe_wait_since"] == since


def test_two_probe_hits_mean_batch(calls, monkeypatch):
    for key in batch_probe.PROBE_KEYS[:2]:
        _collect(calls, monkeypatch, key, True)
    assert batch_probe.state("j") == "hit"
    with pytest.raises(TaskDeferred) as d:
        draft_section.run_draft_section(calls["task"](key=NON_PROBE))
    assert d.value.payload["batch"]["id"] == "batch_1" and calls["sync"] == 0


def test_two_probe_misses_mean_immediate(calls, monkeypatch):
    _collect(calls, monkeypatch, batch_probe.PROBE_KEYS[0], False)
    _collect(calls, monkeypatch, batch_probe.PROBE_KEYS[1], True)
    assert batch_probe.state("j") == "unknown"
    _collect(calls, monkeypatch, batch_probe.PROBE_KEYS[2], False)
    assert batch_probe.state("j") == "miss"
    draft_section.run_draft_section(calls["task"](key=NON_PROBE))
    assert calls["submitted"] == 0 and calls["sync"] == 1


def test_slow_probes_mean_immediate(calls):
    old = time.time() - batch_probe.MAX_WAIT_SECONDS - 10
    draft_section.run_draft_section(calls["task"]({"probe_wait_since": old}, key=NON_PROBE))
    assert calls["submitted"] == 0 and calls["sync"] == 1


def test_failed_probe_batch_counts_as_miss_and_clear_resets(calls, monkeypatch):
    _collect(calls, monkeypatch, batch_probe.PROBE_KEYS[0], True)
    monkeypatch.setattr(claude_client, "batch_drafting_output", lambda b, p: (None, True))
    for key in batch_probe.PROBE_KEYS[1:]:
        draft_section.run_draft_section(calls["task"]({"batch": {"id": "b", "submitted": time.time()}}, key=key))
    assert batch_probe.state("j") == "miss"
    batch_probe.clear("j")
    assert batch_probe.state("j") == "unknown" and not calls["store"]
