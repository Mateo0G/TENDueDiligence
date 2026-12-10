# Pipeline map (as of `feat/accuracy-80` branch point, commit df8d956)

The app has two Railway services built from this repo: `web` (FastAPI, `app/main.py`) and `worker` (`app/worker.py`). They share a Postgres database (`app/db.py`, `app/repo.py`, Alembic migrations in `alembic/versions/`) and an R2/S3 bucket (`app/storage.py`). The web service only creates tasks. The worker claims ready tasks (`tasks.depends_on` all completed, `run_after` passed) and runs the handler registered for `task_type` (`app/tasks/*.py`). All Claude calls go through `app/claude_client.py::_create`. That function logs every call to `api_usage` (tokens, cache, web searches, $) and enforces the budget guard (`app/usage.py`: soft limit $4.50, hard limit $5.00 per job).

## 1. Ingestion, OCR and caching (Stage 1, automatic after upload)

| Step | Where | Notes |
|---|---|---|
| Upload | `POST /jobs/{id}/dataroom` | Zips are expanded. Each file goes to R2 and a `dataroom_files` row (sha256, size, path). Duplicate content is skipped. |
| Classification | `app/classify.py` | Filename/path rules give a category and the industry vertical. |
| Page extraction | `app/ingest.py::extract_document` | Per page: PyMuPDF text, then Tesseract OCR (250 dpi, confidence ≥ 60), then a vision fallback for pages OCR cannot read. Handles xlsx/pptx/docx/email/images. Stored per page in `document_pages`. Per-file coverage goes in `dataroom_files.pages_extracted / page_count`, and the job's coverage table feeds the UI. |
| Extraction cache | `extraction_cache` table, keyed by file sha256 + `EXTRACT_VERSION` | Re-uploading the same file in any job does not re-extract it. |
| Execution status | `app/ingest.py::execution_status` | Regex over signature pages (DocuSign envelope, `/s/`, filled vs blank signature lines), giving `executed / unsigned / unclear` plus the signature pages. |
| Fact cards | `app/reading.py` (task `read_files`, 6 files per task) | Haiku 5.5 through the **Batch API** (`READ_BATCH=1`) reads selected pages (all pages for dense documents; head and tail for long routine ones) and returns a `FactCard` (`app/models.py`): summary, doc type, **document date**, parties, executed y/n, key facts, figures, typed `people / agreements / performance_metrics / ip_events`, and issues. It is cached by content hash + `CARD_VERSION` (3). |
| Digest | `reading.card_to_digest` → `dataroom_files.digest` (JSON) | This is what the rest of the pipeline reads. |

**Dates and versions.** `FactCard.document_date` is the date the model reads from the text, not the file's modified time. There is no `added_date`: the upload time is in `dataroom_files.created_at`, but nothing uses it. Versions are handled at the start of Stage 2 by `app/supersession.py`. One Haiku call over metadata lines groups document families and marks each file `is_current` or `superseded_by`, with a `family_history` line. Superseded files are dropped from the evidence pack and from page retrieval. Execution status has only two values (executed vs unsigned/draft); there is no `form / partially_signed / superseded` distinction at file level.

## 2. The prompt library and section generation (Stage 2)

- **The prompt-library spreadsheet** (`reference/Due_Diligence_Report_Prompts.xlsx`) is **not** used to draft sections. `scripts/parse_prompts.py` turned it into `app/qa_spec.py`, which drives Stage 4 QA only. Report structure, headings and per-subsection writing guidance live in Python: `app/sections_spec.py` (15 reports, ~90 subsections, 24 drafting tasks).
- **Task graph** (`app/pipeline.py::create_stage2_tasks`):
  1. `key_facts` (`app/tasks/key_facts.py`): supersession, then `app/structured.py` (cap table, rounds, scenarios and grants parsed from xlsx in Python), then one Sonnet call that writes the Key Facts sheet (`KeyFactsOutput`).
  2. `research` (parallel with step 1; `app/tasks/research.py`): Haiku 5.5 runs web searches per topic, then Sonnet writes the research memo. Results are cached 30 days per company.
  3. `warm_cache`: builds rosters (`app/rosters.py`: people, agreements, metrics, IP events, employer-vs-competitor overlaps), stores the **drafting context** (system prompt + Key Facts + research memo + evidence pack ≤ 170k chars, `app/evidence.py::build_drafting_context`), and makes one call to write the prompt cache.
  4. 21 `draft_section` tasks in parallel (`app/tasks/draft_section.py`). Each shares the cached prefix. Its per-call user content (`pipeline.build_user_content`) contains:
     - **a style excerpt of the approved CARI report (`reference/style_guide.json`, up to 18k chars) and a target length taken from it. This is an answer-key leak; see the accuracy plan, item 0;**
     - the subsection list with guidance;
     - sibling parts;
     - the roster for the report;
     - required spreadsheet facts;
     - primary-source spreadsheet text;
     - **must-include documents and clauses** (`config/section_must_include.yaml`);
     - BM25 page retrieval per subsection (`evidence.retrieve_pages`, at most 2 pages per file).
  5. `exit_summary`, `open_items` and `executive_summary` depend on the drafted parts.
  6. `absence_check` runs `app/verify.py`:
     - the absence check (`app/absence.py`: "missing/unsigned" claims tested against the room);
     - required-fact coverage;
     - contradictions against a fact store (Haiku, batches of 120 sentences);
     - forbidden phrases;
     - then one Sonnet rewrite call for every flagged paragraph.
- **Models** (`app/model_config.py`): drafting on Sonnet 5 with reasoning off; reading, research search, checks and QA on Haiku 5.5.

## 3. Executive summary

It is drafted **from the drafted sections**, not from raw documents. `executive_summary` depends on every drafting task, and `build_dependency_context(summary_context=True)` passes each section as a compressed summary. It also sees the shared cached prefix (Key Facts sheet + evidence pack). So it reads both section outputs and the raw evidence digests. There is no sentence-to-source traceability.

## 4. Where numbers are computed

- `app/structured.py` (Python):
  - cap table: outstanding, fully diluted, pool and holders;
  - round prices from the securities ledger;
  - conversion price = cap ÷ FD;
  - discounts versus preferred prices;
  - next-round price = pre-money ÷ (FD + conversion shares) **without accrued interest or warrant shares** (this is error E4);
  - scenarios and grants.
- Everything else (cash totals, runway, capital raised, step-ups in prose) is computed by the model, if at all.

## 5. .docx assembly

`app/docx_builder.py::build_report_docx(name, sections, logo, coverage)` renders `report_sections` (JSON blocks: paragraphs, bullets and tables per section key) into Word. It adds the cover page, the TEN Capital disclaimer (from `reference/AccuBreath_Due_Diligence_Report.docx`), the TOC and the coverage appendix. `GET /jobs/{id}/draft.docx` renders it live, so edits made during review show up immediately. Stage 6 (`final_render`) stores the final report.

## 6. Running it

There is no local run path today. The machine has no API key, Postgres or R2 credentials. Runs happen against a deployment:

- **Full generation:**
  1. `POST /jobs`, then `POST /jobs/{id}/dataroom` (zip).
  2. Reading runs automatically.
  3. `POST /jobs/{id}/stage2`, then `/stage3`, then `/approve-draft`, then `/stage4`, `/stage5` and `/stage6`.

  The script that drives this end to end will be `eval/run_generation.py`.
- **Single-section regeneration:** `POST /jobs/{id}/stage2/restart` re-drafts every part (reading is not repeated: about $3.5). `POST /jobs/{id}/ab-draft` re-drafts one drafting task into a side table for A/B comparison. This round adds a per-task re-draft that writes in place (`--sections`).
- **Cost per run** (from `GET /jobs/{id}/cost_report.json`):

| Run | Ingest | Research | Drafting + verify | QA | Gap + mitigation | Total |
|---|---|---|---|---|---|---|
| Nov 15 (job 4742c65f, full pipeline, Sonnet QA) | $0.26 | $0.06 | $3.50 | $0.41 | $0.16 | **$4.39** |
| Nov 23 "Cari Final" (Stages 1–2, cached ingest) | $0.00 | $0.19 | $3.82 + $0.77 verify | — | — | **$4.77** |

The verification pass on Nov 23 cost $0.77: 42 contradiction calls and 2 rewrite calls that each hit the 32k output cap. Research ran only 7 web searches, where the design is 19.
