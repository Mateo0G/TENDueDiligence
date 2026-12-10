# Accuracy plan: ~64% → ≥80% on the CARI golden findings

Runs happen on a **staging Railway environment** that deploys `feat/accuracy-80`. Nothing goes to `master`. The scoring harness runs locally. Its judge calls Claude directly when `ANTHROPIC_API_KEY` is set, and otherwise goes through a token-protected staging endpoint that only proxies the judge call and never stores anything.

## Item 0: remove answer-key leakage and CARI-specific hardcoding (before the baseline)

The audit found that generation currently reads the answer key:

| Leak | Where | Fix |
|---|---|---|
| Up to 18k characters of the **approved Nov 10 CARI report** in every drafting call as a "style example", plus target lengths taken from it | `reference/style_guide.json`, `app/reference_report.py::style_excerpt`, `pipeline.build_user_content` | Delete `style_guide.json` from the repo. A new `reference/style_skeleton.json` keeps only facts-free structure per subsection: block order (paragraph/table/bullets), table column headers with names scrubbed, and a length band. Add a written voice guide (`prompts/voice_guide.md`). |
| Research seed lists copied from the approved report's competitors, comparables and exits (ARK, ProciseDx, SpinChip, Epocal, LEX…) and CARI keywords (methadone, EDDP, opioid) | `config/industry_candidates.yaml` | Drop the named seeds. Research starts from companies named in the data room plus web search. Keep only generic industry keywords. |
| CARI example in a prompt ("calling a whole-blood test a fingerstick test") | `app/claude_client.py` | Use a generic example. |
| Hardcoded company filter `"cari"` | `app/verify.py` | Use the job's company names. |

**Guard test** (`tests/test_no_answer_key_in_generation.py`):
- (a) no module under `app/`, `calc/`, `config/`, `prompts/` or `reference/` opens or imports anything under `tests/` (fixtures or golden);
- (b) no generation file contains any distinctive `key_value` from `cari_golden_findings.json` (figures with digits, proper names ≥ 5 characters, filing numbers).

The **real baseline** is the current pipeline minus the leak. Sabina's 64% was scored on a report generated *with* the leak, so the honest starting point may be lower.

## Phase 1: evaluation harness

- `eval/score_report.py`: loads .docx or .md and maps headings to the 8 eval sections (`eval/section_map.yaml`). For each finding it assembles the section text, the matching Executive Summary paragraph, and passages elsewhere containing a `key_value` (number-normalized). It makes one judge call per eval section (8 calls, Sonnet), applies number normalization in Python, writes `eval/results/<ts>/scores.json` and `summary.md`, and diffs against the previous run. It also computes a wording-overlap metric (reported only).
- `eval/judge.py`: prompt and strict-JSON schema; temperature 0; local key or staging proxy.
- `eval/run_generation.py`: drives staging (upload room → Stages 1–3 → `draft.docx` → score). `--sections task_key,...` re-drafts only those tasks in place (new endpoint `POST /jobs/{id}/redraft`) and re-runs verification.
- Determinism: judge the baseline twice and require ≤ 2 points of difference. Calibration: score `CARI_Health_due_diligence_report_1.docx` and compare with Sabina's 64% and her per-section numbers.

## Phase 2: fixes, mapped to files

| # | Mechanism | Files | Model / cost |
|---|---|---|---|
| 2.1 | **Document registry**: `doc_type`, `doc_date`, `added_date` (`dataroom_files.created_at`), `execution_status ∈ {executed, partially_signed, unsigned, draft, form, superseded, unknown}`, `family_key`, `canonical` | new `app/registry.py`; `app/models.py` (FactCard v4 adds `instrument_state`); `app/reading.py` (CARD_VERSION 4); `app/supersession.py` (families on Haiku; canonical = latest executed in family, chosen in Python); migration `registry` JSON on jobs; `GET /jobs/{id}/registry` | Card v4 forces one re-read per room: ~$0.30 on the Batch API, then cached |
| 2.2 | **Fact ledger** with authority ranking, conflict resolution (latest date at highest authority, losers kept in `superseded_by`, ties marked `unresolved`) and issue tracking (open / in_progress / resolved + resolving document) | new `app/ledger.py`; FactCard v4 adds `ledger_facts[{subject, attribute, value, unit, as_of, quote}]` and `issues[{text, status_words}]`; one Haiku call matches open issues against later documents; sections get "ledger facts + issues for this section" first | Facts are extracted in the same card pass (no extra pass). Issue resolution on Haiku: ~$0.03 |
| 2.3 | **Absence/signature gate**: every missing/unsigned/undated/not countersigned/undocumented claim is checked against registry families + full-text search + counsel/company-response/system records, with queries logged | `app/absence.py` (claim types widened, registry search), `app/verify.py` | Haiku extraction plus Python: ~$0.02 |
| 2.4 | **Entity and role register**: people/orgs → roles with dates; "signs for entity" kept separate from "entity holds governance rights"; role claims in the final report checked against it | `app/rosters.py` → register (orgs, roles, signatory_for); `app/verify.py` role check | Python plus the Haiku claim pass below |
| 2.5 | **Deterministic calculator**: cap price, note conversion shares with accrued simple interest, warrant shares, priced-round price with its share base shown, step-up, runway, cash = sum of accounts at the latest statement, capital raised by program | new `calc/` package + `tests/test_calc.py` (the brief's fixture test: $5.137 vs $5.261); `app/structured.py` calls `calc`; note terms and dates come from the ledger and securities ledger, with assumptions stated next to each figure | $0 |
| 2.6 | **Required-metrics schema** per section and executive summary: filled from ledger/calculator, otherwise "not in data room"; a missing metric triggers one targeted repair | `config/required_metrics.yaml`; `app/verify.py::required_facts` becomes schema-driven | Part of the existing rewrite call |
| 2.7 | **Recency**: latest-update window (doc_date/added_date ≤ 30 days before the newest document, plus every company response and counsel letter) passed to every section; executive summary opens with an "Update" paragraph | `app/registry.py`, `app/pipeline.py`, `app/sections_spec.py` (exec summary intro guidance) | ~1k tokens per call |
| 2.8 | **Calibration guide** (stage-appropriate gaps, company figure first, interim vs current plan, experience as strength, billing route vs code, severity scale, balanced verdicts) | `prompts/calibration_guide.md`, injected into the cached system prompt | Cached, about +$0.01 |
| 2.9 | **Executive summary from sections**: built from finished sections (full text, not summaries) + ledger headline facts + headline metrics + register; each sentence carries hidden `source_fact_ids` in the intermediate JSON | `app/sections_spec.py`, `app/pipeline.py`, `app/models.py` (sentence-level source ids), stored in `report_sections.meta` | No change |
| 2.10 | **Cross-section consistency pass**: Haiku extracts atomic claims; Python groups them by subject/attribute and compares with each other and the ledger; paragraph-only rewrites; `consistency_report.json`; the run fails on unresolved conflicts in required metrics | `app/verify.py` (replaces the 120-sentence contradiction batches); rewrites split per report so none hits the output cap | Today's verify costs $0.77; target ≤ $0.35 |
| 2.11 | (Optional) Update mode | later, after ≥ 80% in fresh mode | — |

Also fixed along the way: research ran only 7 of 19 planned searches on Nov 23. I'll check whether the topic loop exits early.

## Cost

Baseline measured at $4.39–4.77 per report. Removing the style excerpts saves ~$0.25 (≈ 4.5k uncached tokens × 24 calls). Cheaper verification saves ~$0.4. Card v4 adds about $0.30 on a first read only, and the ledger and checks about $0.10. **Projected: ~$4.3–4.6 on a first run, ~$4.0 on re-runs.** The $5.00 hard guard stays.

## Order of work

1. Item 0 (leak) + guard test.
2. Phase 1 harness, calibrated on the baseline .docx.
3. Fresh baseline without the leak, on staging.
4. 2.5 calculator.
5. 2.8 calibration.
6. 2.1 + 2.2 registry/ledger.
7. 2.3.
8. 2.4.
9. 2.6.
10. 2.7.
11. 2.9.
12. 2.10.

Each step: re-draft the affected sections, score, then log in `docs/accuracy_log.md`.
