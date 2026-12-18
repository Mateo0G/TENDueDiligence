"""Drafting through the Message Batches API: submit and defer, collect,
fall back to immediate drafting when a batch fails or runs too long."""
import time

import pytest

from app import claude_client, pipeline, repo
from app.sections_spec import SECTION_SPECS as SPECS
from app.tasks import draft_section
from app.tasks.registry import TaskDeferred


@pytest.fixture
def calls(monkeypatch):
    log = {"submitted": 0, "sync": 0, "persisted": [], "cancelled": 0}
    spec = SPECS[0]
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
    log["task"] = lambda payload=None, attempts=0: {
        "id": "t1", "attempts": attempts,
        "payload": {"job_id": "j", "company_name": "Acme", "task_key": spec.task_key, **(payload or {})}}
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
    monkeypatch.setattr(claude_client, "batch_drafting_output", lambda b, p: "batch-output")
    out = draft_section.run_draft_section(calls["task"]({"batch": batch}))
    assert calls["persisted"] == ["batch-output"] and out["batch"] == "batch_1"
    assert calls["submitted"] == 1 and calls["sync"] == 0


def test_failed_or_slow_batch_drafts_immediately(calls, monkeypatch):
    monkeypatch.setattr(claude_client, "batch_status", lambda b: "ended")
    monkeypatch.setattr(claude_client, "batch_drafting_output", lambda b, p: None)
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
    monkeypatch.setattr(claude_client, "batch_drafting_output", lambda b, p: "short-batch-output")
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
