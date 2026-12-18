---
name: dd-leak-check
description: Check a generated DD report for content leaking from another company - CARI Health names or figures, healthcare wording when the medical module is off, phrasing copied from a reference report - and compare length and "not in data room" counts with a baseline. Use after any prompt, outline, module or template change, and on every non-CARI report at a checkpoint.
---

# DD leak check

Base prompts and outlines must stay industry-neutral. Industry content may only come
from optional modules that the company's own documents switch on. This check proves
that on real output.

```bash
export PYTHONPATH="$(pwd -W)"
.venv/Scripts/python eval/leak_check.py <report.docx> --company "<name>" \
    --reference "tests/fixtures/<company>/<TEN report>.docx" \
    --baseline eval/results/runs/<earlier run>/report.docx [--health-ok] [--json out.json]
```

- `--health-ok`: only when the job's profile switched the medical module on
  (`GET /jobs/<id>/profile`).
- `--reference`: that company's own TEN report. Shared 8-word phrases with it are
  reported; heavy overlap means copying instead of writing from the documents.

## What the output means

- **CARI names / CARI figures:** must be none for every other company. Any hit is a
  leak; find its source (prompt, outline, layout reference, cached research) and fix
  the cause. Never just filter the word out.
- **Healthcare terms:** count and examples. Some are legitimate:
  - "hospitality";
  - food-safety FDA;
  - an IP "clearance search".

  Read each one in context before calling it a leak. Terms from the medical module's
  `terms` list should not appear when the module is off.
- **8-word phrases shared with the CARI report:** the disclaimer and house table
  headers are expected. Anything else means copied content.
- **Words per report:** compare with TEN's own report for the company (target: within
  about 1.5x) and with the baseline.
- **"not in data room" / "unverified":** should fall over time. Missing figures belong
  in the Open Items report, not repeated in each section.

## Healthcare bleed: where it has come from before

- `reference/style_skeleton.json`: the layout reference built from a healthcare report.
  It is filtered by the inactive modules' `terms`, and labelled with the job's own titles.
- Required-metric patterns in `config/required_metrics.yaml`.
- Research topics in `app/claude_client.py` (`RESEARCH_TOPICS`).
- The guard test `tests/test_industry_neutral.py`. Extend it when a new path is found.
