# CARI Health evaluation fixtures (local only, git-ignored)

EVALUATION ONLY. Nothing under `tests/` may be read by generation code
(enforced by `tests/test_no_answer_key_in_generation.py`).

Expected files:
- `CARI_Health_DD_Report_UPDATED_Nov_10_2026.pdf` -- approved handmade report (ground truth)
- `CARI_Health_DD_Report_UPDATED_Nov_10_2026.docx` -- same, Word version (for the wording-overlap metric)
- `CARI_Health_DD_Report_FINAL_Nov_4_2026.docx` -- previous approved version (Nov 10 changes in yellow)
- `CARI_Health_due_diligence_report_1.docx` -- generated baseline Sabina scored (~64%)
- `cari_golden_findings.json` -- 70 findings in 8 sections
