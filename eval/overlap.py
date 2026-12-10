"""Wording overlap with the reference report -- reported, never optimized
for: the goal is our own text with correct facts, not copied text.

Metric: the share of the generated report's word 4-grams that also occur in
the reference report (after lower-casing and stripping punctuation)."""
import re


def _grams(text: str, n: int = 4) -> list[tuple]:
    words = re.findall(r"[a-z0-9$%.,]+", text.lower())
    words = [w.strip(".,") for w in words if w.strip(".,")]
    return [tuple(words[i:i + n]) for i in range(len(words) - n + 1)]


def overlap_pct(generated: str, reference: str) -> float:
    gen = _grams(generated)
    ref = set(_grams(reference))
    if not gen:
        return 0.0
    return round(100 * sum(1 for g in gen if g in ref) / len(gen), 1)
