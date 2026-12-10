# Accuracy log

Scores are from `eval/score_report.py` against `tests/fixtures/cari_health/cari_golden_findings.json`, with the judge on `claude-sonnet-5` at temperature 0. The judge cannot use temperature 0: Sonnet 5 rejects the parameter. Stability is checked by judging twice instead; on the Nov 20 report the two runs differed by 1.4 points (15 verdicts), within the 2-point limit. A Python guard turns a "full" verdict into "partial" when a numeric key value is absent from the text the judge saw.

Calibration: Sabina's 64% falls between the Nov 15 (49%) and Nov 20 (74%) reports, so it was probably given to a different report. Which report she scored is still to be confirmed.

"Pending" means the change is committed but has not been scored yet. Scoring needs the staging environment or a local `ANTHROPIC_API_KEY`.

| # | Change | Commit | Sections to re-draft | Overall | Per section | Contradictions | Cost / run |
|---|---|---|---|---|---|---|---|
| 0 | Answer key removed from generation; structure-only style skeleton | b9cfa21 | all (fresh run) | pending (new baseline) | | | |
| — | Baseline: Nov 20 report (generated while the approved report leaked into prompts) | judge fix | — | 74.3% (76.4% before the guard; 2nd run 75.0%, −1.4 pts) | Sales 80, Financial 79, Team 94, Sci/Reg 71, IP 50, Corporate 70, Contracts 75, Comp/Exit 100 | 3 (F10 $5.26, I01 three filings, R01 POC framing) | judge $1.32 for 2 runs |
| — | Reference point: Nov 15 report (job 4742c65f, also leaked) | judge fix | — | 48.6% (50.7% before the guard) | Sales 35, Financial 46, Team 56, Sci/Reg 57, IP 44, Corporate 65, Contracts 69, Comp/Exit 30 | 4 (F02, F04, I01, S01) | judge $0.63 |
| 2.5 | Deterministic calculator: next-round price with interest and warrants; cash runway | e1f009f | Financial, Corporate, Executive Summary | pending | | | |
| 2.8 | Calibration guide in the drafting and gap-analysis system prompts | (this commit) | all | pending | | | |
