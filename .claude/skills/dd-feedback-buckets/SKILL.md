---
name: dd-feedback-buckets
description: Sort reviewer feedback on a DD report (e.g. Sabina's comments, the scorer's missed or contradicted findings) into cause buckets and turn each into a general fix that helps every startup. Use when new feedback or a new score breakdown arrives, before changing any prompt.
---

# DD feedback buckets

Feedback on one company's report must turn into fixes that work for every startup.
Never tune wording until the output copies the approved report. Never put a company's
names, figures, products, competitors or industry terms into prompts, templates,
schemas or code. Never use an approved report as a few-shot example.

## 1. Collect

- The reviewer's comments, quoted with their location in the report.
- The scorer's verdicts (`eval/results/<run>/summary.md`): missing / partial /
  contradicts, by finding id (F = financial, C = corporate, K = contracts, T = team,
  I = IP, R = regulatory/science, S = sales, X = competition/exit).

## 2. Sort each item into one bucket

| Bucket | Cause | Typical fix |
|---|---|---|
| A. Writing | the evidence was there; the report misused, skipped or contradicted it | calibration rule, outline guidance, required metric, verification check |
| B. Reading | the fact never reached the writer (unread file or page, sampled document, bad extraction) | ingest/reading change; check `coverage.json` |
| C. Arithmetic | a figure that needs calculation was computed by the model | move it to `calc/` or `app/structured.py` as a COMPUTED fact |
| D. Latest document | an older document won over a newer answer (response letter, counsel letter, system record) | registry authority, must-include patterns, issue tracker |
| E. Industry | needs domain knowledge | an optional module in `config/industry_modules/`, switched on by the company's own documents |
| F. Judgment / style | house view or tone, not a fact | outline guidance; only if it holds for every company |

For each item, find the cause in the run's artifacts before choosing a bucket: the
evidence pack, the Key Facts sheet, `verification_log.json`, `consistency_report.json`
and `coverage.json`.

## 3. Write the table into docs/PROGRESS.md

For each item: the feedback, the finding ids, the bucket, the cause found, the general
fix, the risk to other startups, and the status. Group items by bucket and rank them by
expected gain for the effort.

## 4. Check every fix against the rules

- Does it name the company, its figures, products, competitors or industry? It belongs
  in a module or nowhere.
- Would it make the Cycling Designs or Sugarfina reports worse? Run the `dd-leak-check`
  skill on them after the change.
- Does it work by copying the approved report's wording? Fix the cause instead.
- If the code contradicts the brief, tell the user instead of guessing.
