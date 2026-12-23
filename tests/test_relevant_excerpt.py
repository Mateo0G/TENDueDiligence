"""Must-include: a long latest-answer document gives its opening plus the
passages that match the report, and only documents given in full are kept
out of page retrieval."""
from app import evidence


def test_relevant_excerpt_keeps_opening_and_matching_passage():
    text = ("From counsel to the company, October 30. " + "filler words here. " * 100
            + "unrelated boilerplate text. " * 300
            + "Section 83(b) elections were not required; shares validly issued. " + "more filler. " * 200)
    out = evidence._relevant_excerpt(text, ["corporate records 83(b) elections validly issued shares"], 3_100)
    assert out.startswith("From counsel")
    assert "validly issued" in out and "[...]" in out
    assert len(out) <= 3_100 + 20


def test_must_include_reports_complete_files(monkeypatch):
    files = [
        {"id": 1, "original_filename": "short email.pdf", "source_path": "Corp/short email.pdf", "digest": {}},
        {"id": 2, "original_filename": "DD response.pdf", "source_path": "Corp/DD response.pdf", "digest": {}},
    ]
    texts = {1: "Short email: confirmed.", 2: "Response opening. " + "pad " * 3000 + "status table: insurance renewal"}
    monkeypatch.setattr(evidence, "_current_files", lambda job: files)
    monkeypatch.setattr(evidence, "file_text", lambda f: texts[f["id"]])
    monkeypatch.setattr(evidence, "_must_include_config", lambda: {"corp": {"budget": 10_000, "documents": [
        {"match": "email", "max_docs": 1, "max_chars": 2_000},
        {"match": "response", "max_docs": 1, "max_chars": 2_000, "select": "relevant"}]}})
    text, used, complete = evidence.must_include("j", "corp", ["insurance renewal status"])
    assert complete == {"Corp/short email.pdf"}
    assert "insurance renewal" in text and "(verbatim passages most relevant" in text
