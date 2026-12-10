# Evaluation shortcuts (see eval/). STAGING_URL must point at the staging deployment.
# Judge transport: ANTHROPIC_API_KEY locally, or JUDGE_URL + EVAL_TOKEN for the staging proxy.
REPORT ?= tests/fixtures/cari_health/CARI_Health_due_diligence_report_1.docx
ZIP ?= $(HOME)/Downloads/Data Room-20261113T221007Z-1-001.zip

.PHONY: test score eval eval-sections
test:
	.venv/Scripts/python -m pytest -q tests

score:            ## score an existing report: make score REPORT=path.docx
	.venv/Scripts/python -m eval.score_report "$(REPORT)" --label "$(LABEL)"

eval:             ## fresh CARI generation on staging + score
	.venv/Scripts/python -m eval.run_generation --base "$(STAGING_URL)" --zip "$(ZIP)" --label "$(or $(LABEL),fresh)"

eval-sections:    ## make eval-sections JOB=<id> SECTIONS=financial_1,financial_2
	.venv/Scripts/python -m eval.run_generation --base "$(STAGING_URL)" --job "$(JOB)" --sections "$(SECTIONS)" --label "$(or $(LABEL),sections)"
