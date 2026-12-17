"""Absence/signature gate (2.3): claim detection and the four candidate
searches, with storage mocked. Synthetic data only."""
from rank_bm25 import BM25Okapi

from app import absence, evidence


def test_claim_phrases_detected():
    for s in ["The amendment is undated.", "The consent was not countersigned by the investor.",
              "The license is undocumented.", "Only a form of warrant was provided.",
              "The assignment has not been recorded.", "The offer letter lacks a signature.",
              "The IRA is pending execution.", "One copy shows the signature line blank.",
              "The notes may not be fully executed.", "The warrant counterpart is unsigned."]:
        assert absence.ABSENCE.search(s), s
    assert not absence.ABSENCE.search("The note carries 6% simple interest.")


def _file(i, path, dtype, title, summary, family="", superseded_by="", status="executed"):
    return {"id": i, "original_filename": path.split("/")[-1], "source_path": path, "digest": {
        "document_type": dtype, "title": title, "summary": summary, "parties": [], "key_facts": [],
        "signatories": [], "document_date": "2030-05-01", "instrument_state": status,
        **({"family": family} if family else {}), **({"superseded_by": superseded_by} if superseded_by else {})}}


def test_candidates_use_text_family_and_answering_docs(monkeypatch):
    files = [
        _file(1, "legal/ira_draft.pdf", "investors rights agreement", "Investors' Rights Agreement (draft)",
              "Draft IRA", family="IRA", superseded_by="legal/ira_signed.pdf", status="draft"),
        _file(2, "legal/ira_signed.pdf", "agreement", "Execution copy", "Signature pages", family="IRA"),
        _file(3, "responses/company_response.pdf", "company response letter", "Response to diligence requests",
              "Answers to the investors rights agreement questions"),
        _file(4, "misc/lease.pdf", "lease", "Office lease", "Lab lease"),
    ] + [_file(10 + k, f"misc/filler_{k}.pdf", "invoice", f"Invoice {k}", f"Routine invoice for supplies batch {k}")
         for k in range(20)]
    chunks = [{"path": "legal/ira_signed.pdf", "page": 9, "label": "",
               "text": "IN WITNESS WHEREOF the parties have executed this Investors Rights Agreement /s/ Jane Doe"}] + [
        {"path": f"misc/filler_{k}.pdf", "page": 1, "label": "", "text": f"Invoice {k} for laboratory supplies"}
        for k in range(20)]
    monkeypatch.setattr(evidence, "unique_files", lambda job_id: (files, 0))
    monkeypatch.setattr(evidence, "_page_index",
                        lambda job_id: (BM25Okapi([evidence._tokens(c["text"]) for c in chunks]), chunks))
    claims = [{"id": "c0", "claim": "No executed Investors Rights Agreement is in the data room."}]
    cands, log = absence.candidates("job", claims)
    paths = log[0]["candidates"]
    assert "legal/ira_draft.pdf" in paths
    assert "legal/ira_signed.pdf" in paths            # via text hit and family
    assert "responses/company_response.pdf" in paths  # answering document
    assert "misc/lease.pdf" not in paths
    signed = next(c for c in cands["c0"] if c.startswith("[legal/ira_signed.pdf]"))
    assert "executed" in signed and "Matching text" in signed
    draft = next(c for c in cands["c0"] if c.startswith("[legal/ira_draft.pdf]"))
    assert "superseded by legal/ira_signed.pdf" in draft
