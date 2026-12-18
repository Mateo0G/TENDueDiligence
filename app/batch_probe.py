"""Staggered batch drafting: probe the prompt cache before batching the rest.

Batched requests read the shared prefix from the prompt cache only on a
best-effort basis. In one run in four, every batched drafting call missed
it: each wrote the ~130k-token prefix again, and the job went past the $5
limit ($8.00, executive summary refused). A batched miss costs more than an
immediate call that hits the cache.

So the first PROBES independent drafting parts go out as batches; each
records whether its answer read the cache. The other parts wait until two
probes agree: two hits -> batch, two misses -> draft immediately. A probe
that could not use its batch counts as a miss. Waiting longer than
MAX_WAIT_SECONDS also means drafting immediately. The outcomes live in
storage; warm_cache clears them at the start of each Stage 2 run.
"""
import json
import logging

from app import storage
from app.sections_spec import SECTION_SPECS

log = logging.getLogger("batch_probe")

PROBES = 3
MAX_WAIT_SECONDS = 20 * 60
PROBE_KEYS: tuple[str, ...] = tuple(s.task_key for s in SECTION_SPECS if not s.depends_on)[:PROBES]


def _key(job_id, task_key: str) -> str:
    return f"batches/{job_id}/probe-{task_key}.json"


def is_probe(task_key: str) -> bool:
    return task_key in PROBE_KEYS


def record(job_id, task_key: str, hit: bool) -> None:
    if not is_probe(task_key):
        return
    try:
        storage.put_bytes(_key(job_id, task_key), json.dumps({"hit": bool(hit)}).encode("utf-8"),
                          content_type="application/json")
    except Exception as exc:  # a lost outcome only means waiting for the others or the timeout
        log.warning("probe %s: %s", task_key, exc)


def state(job_id) -> str:
    """'hit', 'miss' or 'unknown' (fewer than two probes agree yet)."""
    hits = misses = 0
    for k in PROBE_KEYS:
        try:
            hit = json.loads(storage.get_bytes(_key(job_id, k)).decode("utf-8"))["hit"]
        except Exception:
            continue
        hits += bool(hit)
        misses += not hit
    need = min(2, len(PROBE_KEYS))
    return "hit" if hits >= need else "miss" if misses >= need else "unknown"


def clear(job_id) -> None:
    for k in PROBE_KEYS:
        try:
            storage.delete(_key(job_id, k))
        except Exception:
            pass
