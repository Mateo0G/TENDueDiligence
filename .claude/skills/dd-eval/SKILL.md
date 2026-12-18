---
name: dd-eval
description: Run a DD report generation on staging and measure it - Stage 2 restart or fresh job, CARI accuracy score against the golden findings, cost per stage, page coverage, and the accuracy log entry. Use when asked to evaluate, score, benchmark or re-run a report on staging.
---

# DD eval: staging run, score, cost, coverage

Generation runs only on staging (`https://tenduediligence-staging.up.railway.app`,
which deploys branch `feat/accuracy-80`). There is no local database. Never run
against production, never change Railway env vars, and never touch the production
database. **Each staging run costs real money (about $3-5), so ask the user before
starting one**, and ask before any push.

## Setup (every shell)

```bash
cd "<repo>"; set -a; . ./.env; set +a      # ANTHROPIC_API_KEY for the local judge
export PYTHONPATH="$(pwd -W)"              # eval/* imports `eval` and `app`
```

Do not import `app.main` in a script: it runs a migration on startup.

## Jobs

| Company | Job id | Notes |
|---|---|---|
| CARI Health | 2679b614-3025-4453-b321-8410416e816f | the medical module must switch on; scored |
| Cycling Designs | 8d6bcfbd-8224-4d97-9005-085b12e5c591 | no module; leak-checked |
| Sugarfina | 03ad4485-5610-440a-ac6e-3fbd3d5807fc | no module; leak-checked |

## Run

After a push, wait about 5 minutes before restarting. Otherwise the old worker can claim
the tasks during the deploy and abandon them, and the next restart then gets a 409.

```bash
B=https://tenduediligence-staging.up.railway.app
.venv/Scripts/python -u eval/run_generation.py --base $B --job <id> --company "<name>" \
    --restart [--reread] --label <label> [--no-score] > <scratchpad>/<label>.log 2>&1 &
```

- `--reread`: first re-reads files whose reading improved (new formats, long documents).
- `--sections a,b`: redraft only those drafting tasks.
- Leave out `--no-score` only for CARI. The runner then scores against
  `tests/fixtures/cari_health/cari_golden_findings.json`.
- Outputs go to `eval/results/runs/<timestamp>-<label>/`: `report.docx`,
  `cost_report.json`, `coverage.json`, `verification_log.json`, `consistency_report.json`.
- To score separately: `eval/score_report.py <report.docx> --company "CARI Health" --label <label>`.

## Read the results

- **Score:** overall %, per section, and the contradicts list (each one is a wrong figure).
- **Cost:** the runner prints each stage (ingestion / research / drafting / verification).
  Targets: under $5 per report, aiming for $4.
- **Coverage:** pages in = extracted = read by the fact-card model, for every file. Any
  file below 100% is listed with its reason.
- Then run the `dd-leak-check` skill on the non-CARI reports.

## Log it

- Add a row to `docs/accuracy_log.md` (committed): the change, commit, score, sections,
  contradictions, and cost.
- Put the details in `docs/PROGRESS.md`. Don't commit PROGRESS.md until the user says so.

The answer key (`tests/fixtures/`) is for evaluation only. Never feed it into
generation, prompts or examples.
