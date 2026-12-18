"""Update mode: snapshot when documents arrive after the draft, the
"Update." opening only in update mode, yellow highlights on what changed."""
import datetime as dt
import io
from types import SimpleNamespace

import docx

from app import pipeline, repo, update_mode
from app.docx_builder import build_report_docx
from app.sections_spec import EXEC_OPENING_GUIDANCE

T0 = dt.datetime(2030, 1, 10, tzinfo=dt.timezone.utc)
SECTIONS = [{"section_key": "financial._intro", "title": "Financial Report", "created_at": T0, "heading_level": 1,
             "content": [{"type": "paragraph", "text": "Cash was $200,000 at June 30 (p. 2)."}]}]


def _files(*added):
    return [{"original_filename": f"f{i}.pdf", "source_path": f"room/f{i}.pdf", "created_at": a, "digest": {}}
            for i, a in enumerate(added)]


def test_snapshot_only_when_documents_arrive_after_the_draft(monkeypatch):
    monkeypatch.setattr(repo, "list_report_sections", lambda job: SECTIONS)
    monkeypatch.setattr(repo, "list_dataroom_files", lambda job: _files(T0 - dt.timedelta(days=3)))
    assert update_mode.snapshot("j") is None
    assert update_mode.snapshot("j", force=True)["new_files"] == []
    monkeypatch.setattr(repo, "list_dataroom_files",
                        lambda job: _files(T0 - dt.timedelta(days=3), T0 + dt.timedelta(days=5)))
    snap = update_mode.snapshot("j")
    assert [f["path"] for f in snap["new_files"]] == ["room/f1.pdf"]
    assert snap["sections"][0]["section_key"] == "financial._intro"
    assert "Documents added since the previous version" in update_mode.render_new_files({"previous_version": snap})


def test_mark_changes_flags_new_figures_and_new_documents_not_rewording():
    previous = {"new_files": [{"path": "room/Counsel_Letter_2030-02.pdf", "title": "", "added": ""}],
                "sections": [{"section_key": "financial._intro", "title": "x", "content": [
                    {"type": "paragraph", "text": "Cash was $200,000 at June 30 (p. 2)."},
                    {"type": "table", "headers": ["a"], "rows": [["Seed", "$1.5M"]]}]}]}
    current = [{"section_key": "financial._intro", "title": "x", "content": [
        {"type": "paragraph", "text": "At June 30 the company held cash of $200,000 (p. 7)."},  # reworded only
        {"type": "paragraph", "text": "Cash fell to $150,000 by September 30."},              # new figure
        {"type": "paragraph", "text": "The Counsel Letter 2030 02 confirms the filing."},     # new document
        {"type": "bullets", "items": ["Runway 12 months", "Seed of $1.5M closed"]},
        {"type": "table", "headers": ["a"], "rows": [["Seed", "$1.5M"], ["Note", "$0.75M"]]}]},
        {"section_key": "ip._intro", "title": "IP", "content": [{"type": "paragraph", "text": "No patents."}]}]
    out = update_mode.mark_changes(current, previous)
    blocks = out[0]["content"]
    assert [b.get("highlight") for b in blocks[:3]] == [False, True, True]
    assert blocks[3]["highlight_items"] == [0]
    assert blocks[4]["highlight_rows"] == [1]
    assert out[1]["content"][0]["highlight"] is True  # a section that did not exist before
    assert update_mode.mark_changes(current, None) is current


def test_highlights_reach_the_word_file():
    sections = [{"section_key": "financial._intro", "title": "Financial Report", "heading_level": 1, "meta": {},
                 "content": [{"type": "paragraph", "text": "Unchanged paragraph.", "highlight": False},
                             {"type": "paragraph", "text": "Cash fell to **$150,000**.", "highlight": True},
                             {"type": "bullets", "items": ["old item", "new item"], "highlight_items": [1]},
                             {"type": "table", "headers": ["Round", "Amount"],
                              "rows": [["Seed", "$1.5M"], ["Note", "$0.75M"]], "highlight_rows": [1]}]}]
    d = docx.Document(io.BytesIO(build_report_docx("Acme, Inc.", sections)))
    lit = {r.text for p in d.paragraphs for r in p.runs if r.font.highlight_color is not None}
    assert {"Cash fell to ", "$150,000", "new item"} <= lit
    assert "Unchanged paragraph." not in lit and "old item" not in lit
    table = d.tables[-1]
    row_lit = [any(r.font.highlight_color is not None for c in row.cells for p in c.paragraphs for r in p.runs)
               for row in table.rows]
    assert row_lit == [False, False, True]


def test_update_paragraph_only_in_update_mode(monkeypatch):
    spec = pipeline.SPEC_BY_TASK_KEY["executive_summary"] if "executive_summary" in pipeline.SPEC_BY_TASK_KEY \
        else next(s for s in pipeline.SECTION_SPECS if s.report == "executive_summary" and "_intro" in s.subs)
    job = {"profile": None, "structured_facts": {}, "rosters": {}}
    monkeypatch.setattr(repo, "get_job", lambda j: job)
    monkeypatch.setattr(pipeline, "evidence_factor", lambda j, s: 1.0)
    monkeypatch.setattr(pipeline.summary_sources, "headline_facts", lambda j: [])
    monkeypatch.setattr(repo, "get_report_section", lambda j, k: None)
    text = pipeline.build_user_content("j", "Acme", spec)
    assert EXEC_OPENING_GUIDANCE in text and "**Update.**" not in text
    job["previous_version"] = {"new_files": [], "sections": [], "drafted_at": "2030-01-10"}
    text = pipeline.build_user_content("j", "Acme", spec)
    assert "**Update.**" in text and EXEC_OPENING_GUIDANCE not in text
