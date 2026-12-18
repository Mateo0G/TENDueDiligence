"""Staggered batch drafting: probe the prompt cache, then batch the rest together.

Batched requests read the shared prefix from the prompt cache only on a
best-effort basis. In one run in four, every batched drafting call missed
it: each wrote the ~130k-token prefix again, and the job went past the $5
limit ($8.00, executive summary refused). A batched miss costs more than an
immediate call that hits the cache.

warm_cache writes the prefix (1-hour cache), then sends the first PROBES
independent drafting parts as ONE batch and waits for it. Two answers that
read the cache -> it sends every other independent part as one more batch
(the API docs advise putting requests that share a cached prefix in the
same batch); otherwise -> those parts are drafted immediately. A probe
batch running longer than MAX_WAIT_SECONDS counts as a miss.

Storage records, per job (cleared at the start of each Stage 2 run and on
a redraft):
- draft-decision.json: {"state": "hit" | "miss", ...}
- draft-group-<task_key>.json: the shared batch a part's answer is in;
  the part's task deletes it once collected, so a retry never collects
  (and pays for) the same answer twice.
The summary parts that depend on others are drafted after the wave: as
their own batch when the state is "hit", otherwise immediately.
"""
import json
import logging

from app import storage
from app.sections_spec import SECTION_SPECS

log = logging.getLogger("batch_probe")

PROBES = 3
MAX_WAIT_SECONDS = 20 * 60
INDEPENDENT_KEYS: tuple[str, ...] = tuple(s.task_key for s in SECTION_SPECS if not s.depends_on)
PROBE_KEYS: tuple[str, ...] = INDEPENDENT_KEYS[:PROBES]
REST_KEYS: tuple[str, ...] = INDEPENDENT_KEYS[PROBES:]


def _prefix(job_id) -> str:
    return f"batches/{job_id}/draft-"


def _put(key: str, value: dict) -> None:
    storage.put_bytes(key, json.dumps(value).encode("utf-8"), content_type="application/json")


def _get(key: str) -> dict | None:
    try:
        return json.loads(storage.get_bytes(key).decode("utf-8"))
    except Exception:
        return None


def save_group(job_id, task_keys, batch_id: str, submitted: float) -> None:
    for k in task_keys:
        _put(f"{_prefix(job_id)}group-{k}.json", {"id": batch_id, "submitted": submitted, "custom_id": k})


def group(job_id, task_key: str) -> dict | None:
    """The shared batch holding this part's answer, if one was sent."""
    return _get(f"{_prefix(job_id)}group-{task_key}.json")


def drop_group(job_id, task_key: str) -> None:
    try:
        storage.delete(f"{_prefix(job_id)}group-{task_key}.json")
    except Exception as exc:
        log.warning("drop group %s: %s", task_key, exc)


def save_state(job_id, state: str, **detail) -> None:
    _put(f"{_prefix(job_id)}decision.json", {"state": state, **detail})


def state(job_id) -> str:
    """'hit', 'miss' or 'unknown' (no decision recorded: draft immediately)."""
    return (_get(f"{_prefix(job_id)}decision.json") or {}).get("state", "unknown")


def decide(hits: dict[str, bool]) -> str:
    return "hit" if sum(bool(v) for v in hits.values()) >= min(2, len(PROBE_KEYS)) else "miss"


def clear(job_id) -> None:
    try:
        keys = storage.list_prefix(_prefix(job_id))
    except Exception:
        keys = [f"{_prefix(job_id)}decision.json"] + [f"{_prefix(job_id)}group-{k}.json" for k in INDEPENDENT_KEYS]
    for k in keys:
        try:
            storage.delete(k)
        except Exception:
            pass
