# Accuracy log

Scores are from `eval/score_report.py` against `tests/fixtures/cari_health/cari_golden_findings.json`, with the judge on `claude-sonnet-5`. The judge cannot use temperature 0: Sonnet 5 rejects the parameter. Stability is checked by judging twice instead; on the Nov 20 report the two runs differed by 1.4 points (15 verdicts), within the 2-point limit. A Python guard turns a "full" verdict into "partial" when a numeric key value is absent from the text the judge saw.

Calibration: the Nov 23 "Cari Final" draft (job d809e7e9, the latest CARI run on production) scores 75.0% here. Sabina's figures for comparison: overall 64; per section Contracts 75 (judge 81), Corporate 70 (60), Competition/exit 70 (100), Sales 67 (65), Financial 61 (75), Science/regulatory 60 (100), IP 58 (67), Team 54 (72). If that is the report she scored, this judge runs about 11 points more generous overall. Sections with 5–7 findings move in 10–20 point steps. Which report she scored is still to be confirmed.

"Pending" means the change is committed but has not been scored yet. Scoring needs the staging environment or a local `ANTHROPIC_API_KEY`.

| # | Change | Commit | Sections to re-draft | Overall | Per section | Contradictions | Cost / run |
|---|---|---|---|---|---|---|---|
| 0 | **Fresh no-leak baseline** (staging job 271ed980, code at b931698: leak removed, calculator, calibration guide) | b931698 | all (fresh run) | **64.3%** (2nd judge run 63.6%, −0.7) | Sales 65, Financial 58, Team 78, Sci/Reg 86, IP 61, Corporate 45, Contracts 69, Comp/Exit 60 | 3 (C03 notes "in progress", I01 three filings, T06 wrong observer) | $4.56 through Stage 3 (ingestion 0.31, research 0.44, drafting + verification 3.74, other 0.07); judge $1.42 for 2 runs |
| — | Baseline: Nov 20 report (generated while the approved report leaked into prompts) | judge fix | — | 74.3% (76.4% before the guard; 2nd run 75.0%, −1.4 pts) | Sales 80, Financial 79, Team 94, Sci/Reg 71, IP 50, Corporate 70, Contracts 75, Comp/Exit 100 | 3 (F10 $5.26, I01 three filings, R01 POC framing) | judge $1.32 for 2 runs |
| — | Reference point: Nov 15 report (job 4742c65f, also leaked) | judge fix | — | 48.6% (50.7% before the guard) | Sales 35, Financial 46, Team 56, Sci/Reg 57, IP 44, Corporate 65, Contracts 69, Comp/Exit 30 | 4 (F02, F04, I01, S01) | judge $0.63 |
| — | Reference point: Nov 23 "Cari Final" draft (job d809e7e9, also leaked) | judge fix | — | 75.0% | Sales 65, Financial 75, Team 72, Sci/Reg 100, IP 67, Corporate 60, Contracts 81, Comp/Exit 100 | 4 (F10 $5.26, S01 2021 census as headline, T05, T06 wrong observer) | judge $0.69 |
| 2.5 | Deterministic calculator: next-round price with interest and warrants; cash runway | e1f009f | Financial, Corporate, Executive Summary | pending | | | |
| 2.8 | Calibration guide in the drafting and gap-analysis system prompts | 333a376 | all | pending | | | |
| 2.1 + 2.2 | Document registry, fact card v4, fact ledger with authority/date resolution, issue tracker | b68d2cd | all (fresh run: card v4 re-reads the room) | pending | | | |
| 2.3 | Absence/signature gate: wider claim types; metadata + full-text + family + response searches, logged | 6882625 | all (verification) | pending | | | |
| 2.4 | Entity/role register; signer vs governance role check | 6ce9fc7 | Team, Corporate, Executive Summary | pending | | | |
| 2.6 | Required-metrics checklist per report, pre-filled from the ledger, checked after drafting | 29900db | all | pending | | | |
| 2.7 | Latest-update documents in every prompt; Executive Summary opens with "Update." | a1c79aa | all | pending | | | |
| 2.9 | Executive summary from full sections with hidden sentence-level source ids | cdfa7a8 | Executive Summary | pending | | | |
| 2.10 | Cross-section consistency pass, small rewrite batches, consistency_report.json + gate | ebc4e08 | all (verification) | pending | | | |
| — | Research uses its full search budget (was 7 of 19) | d056607 | Competition, Exit | pending | | | |
| — | Phase 2 run 1 (job 4403585a) -- INVALID: card v4 schema rejected by the API ("grammar too large"), so no fact cards; drafted without the evidence pack | ebc4e08..1084a64 | all | 60.7% (not a valid measurement) | Sales 60, Financial 67, Team 50, Sci/Reg 50, IP 67, Corporate 55, Contracts 69, Comp/Exit 70 | 1 (R01) | $4.12 through Stage 3, no reading cost; consistency: 35 conflicts, 28 unresolved |
| — | **Phase 2 v2** (staging job 2679b614, fresh run, card v4 strings fix): all Phase 2 items together | 7a329ad | all (fresh run) | **71.4%** (+7.1 vs baseline) | Sales 55, Financial 79, Team 83, Sci/Reg 79, IP 72, Corporate 60, Contracts 81, Comp/Exit 60 | 2 (I01 three filings; T05 looks like a judge error, report text is right) | $5.02 through Stage 3 (ingestion 0.29, research 0.31, drafting 4.24, verification 0.18): cached prefix grew 101k → 166k tokens. Verification did not finish (absence step raised; no consistency pass ran) |
