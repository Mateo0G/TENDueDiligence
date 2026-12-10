# Accuracy log

Scores are from `eval/score_report.py` against `tests/fixtures/cari_health/cari_golden_findings.json`, with the judge on `claude-sonnet-5` at temperature 0. "Pending" means the change is committed but has not been scored yet. Scoring needs the staging environment or a local `ANTHROPIC_API_KEY`.

| # | Change | Commit | Sections to re-draft | Overall | Per section | Contradictions | Cost / run |
|---|---|---|---|---|---|---|---|
| 0 | Answer key removed from generation; structure-only style skeleton | b9cfa21 | all (fresh run) | pending (new baseline) | | | |
| — | Baseline: Nov 20 report scored by the harness (calibration vs. Sabina's 64%) | a4ba2a3 | — | pending | | | |
| 2.5 | Deterministic calculator: next-round price with interest and warrants; cash runway | e1f009f | Financial, Corporate, Executive Summary | pending | | | |
| 2.8 | Calibration guide in the drafting and gap-analysis system prompts | (this commit) | all | pending | | | |
