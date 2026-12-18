"""Document registry and fact ledger (2.1, 2.2): pure-Python parts, with the
one model call mocked. Synthetic data only."""
from types import SimpleNamespace

from app import doc_registry as reg
from app import ledger


def test_parse_date_formats():
    assert reg.parse_date("October 27, 2030") == "2030-10-27"
    assert reg.parse_date("Oct. 7 2030") == "2030-10-07"
    assert reg.parse_date("10/27/2030") == "2030-10-27"
    assert reg.parse_date("as of 2030-06-30") == "2030-06-30"
    assert reg.parse_date("27 October 2030") == "2030-10-27"
    assert reg.parse_date("March 2031") == "2031-03-01"
    assert reg.parse_date("FY2029") == "" or reg.parse_date("FY2029").startswith("2029")
    assert reg.parse_date("") == "" and reg.parse_date("undated") == ""


def test_authority_tiers_and_status():
    cert = {"document_type": "certified copy from the Secretary of State", "instrument_state": "not_applicable"}
    board = {"document_type": "board written consent", "instrument_state": "executed"}
    model = {"document_type": "5-year financial model"}
    deck = {"document_type": "pitch deck"}
    draft = {"document_type": "board written consent", "instrument_state": "draft"}
    old = {"document_type": "board written consent", "superseded_by": "x.pdf"}
    assert reg.authority(cert) == 6 and reg.authority(board) == 5
    assert reg.authority(model) == 3 and reg.authority(deck) == 2
    assert reg.authority(draft) == 2 and reg.authority(old) == 1
    assert reg.execution_status(old) == "superseded"
    assert reg.execution_status({"execution_status": "unsigned_or_draft"}) == "unsigned"


def test_keys_normalize_company_and_plurals():
    own = ledger._own_names(["Acme Robotics, Inc.", "Acme Robotics"])
    assert ledger.subject_key("Acme Robotics, Inc.", own) == "company"
    assert ledger.subject_key("the Company", own) == "company"
    assert ledger.subject_key("Jane Doe", own) == "jane doe"
    assert ledger.attribute_key("Fully diluted shares") == ledger.attribute_key("fully diluted share")
    assert ledger._value_key("$1.2M") == ledger._value_key("$1,200,000")
    assert ledger._value_key("$1.2M") != ledger._value_key("$1.3 million")


def _row(value, authority, as_of, path, attr="cash balance", subject="company"):
    return {"subject": subject, "attribute": attr, "value": value, "as_of": as_of, "quote": "", "path": path,
            "authority": authority, "tags": ["financial"], "key": (subject, ledger.attribute_key(attr))}


def test_resolve_authority_then_date_and_ties():
    facts = ledger.resolve([
        _row("$250,000", 3, "2030-09-30", "model.xlsx"),          # newer but lower authority
        _row("$200,000", 5, "2030-06-30", "bank_june.pdf"),
        _row("$200K", 4, "2030-06-30", "summary.pdf"),             # same value, other format
    ])
    f = facts[0]
    assert f["value"] == "$200,000" and f["source"] == "bank_june.pdf" and f["status"] == "resolved"
    assert f["confirmed_by"] == ["summary.pdf"] and f["superseded"][0]["value"] == "$250,000"
    tie = ledger.resolve([_row("10", 4, "2030-01-01", "a.pdf", attr="employees"),
                          _row("12", 4, "2030-01-01", "b.pdf", attr="employees")])[0]
    assert tie["status"] == "unresolved"


def test_track_issues_shortlists_then_picks(monkeypatch):
    from app import claude_client
    raised = [{"item": "Clarify intended use of the reader device (regulator)", "status": "raised",
               "raised_by": "regulator", "source": "agency_letter.pdf", "date": "2030-03-01"},
              {"item": "Provide signed patent assignment from founder (counsel)", "status": "raised",
               "raised_by": "counsel", "source": "counsel_memo.pdf", "date": "2030-05-01"},
              {"item": "Reconcile bank balance of $145,061.18 (Acme)", "status": "raised", "raised_by": "",
               "source": "balance.pdf", "date": "2030-06-30"}]
    answers = [{"item": "Intended use of reader device limited to laboratories (Acme response p. 2)",
                "status": "resolved", "raised_by": "", "source": "agency_letter.pdf", "date": "2030-04-15"},
               {"item": "Patent assignment from founder executed (counsel)", "status": "resolved",
                "raised_by": "", "source": "assignment.pdf", "date": "2030-01-10"},
               {"item": "Acme hired a controller in 2030 (Acme)", "status": "resolved", "raised_by": "",
                "source": "board.pdf", "date": "2030-07-01"},
               {"item": "Bank statement shows 145061.18 at quarter end", "status": "resolved", "raised_by": "",
                "source": "bank.pdf", "date": "2030-07-05"}]
    cands = ledger.issue_candidates(raised, answers, company_name="Acme Inc.")
    assert cands[0] == [0]   # same document answers its own question
    assert cands[1] == []    # the assignment is dated before the question
    assert cands[2] == [3]   # shared figure; company name and year are not subject words
    seen = []

    def pick(company, issues):
        seen.extend(issues)
        return [SimpleNamespace(issue=n, answer="a") for n, _, _ in issues]

    monkeypatch.setattr(claude_client, "match_open_items", pick)
    out = ledger.track_issues("Acme Inc.", raised, answers)
    assert [n for n, _, _ in seen] == [1, 3]  # issue 2 has no candidate: no model question
    assert out[0]["status"] == "resolved" and out[0]["resolved_by"] == "agency_letter.pdf"
    assert out[1]["status"] == "open" and out[1]["resolved_by"] == ""
    assert out[2]["resolved_by"] == "bank.pdf"


def test_render_lists_multi_source_and_issues_only():
    facts = ledger.resolve([_row("$200,000", 5, "2030-06-30", "bank.pdf"), _row("$250,000", 3, "", "model.xlsx"),
                            _row("4", 4, "", "roster.pdf", attr="employees")])
    text = ledger.render({"facts": facts, "issues": [
        {"item": "Clarify intended use", "status": "resolved", "raised_by": "regulator", "source": "a.pdf",
         "date": "2030-03-01", "resolved_by": "b.pdf", "resolution": "clarified", "resolution_date": "2030-04-01"}]})
    assert "cash balance: $200,000" in text and "superseded: $250,000 (model.xlsx)" in text
    assert "employees" not in text  # single source: already in the evidence pack
    assert "[resolved] Clarify intended use" in text and "by b.pdf" in text


def test_card_string_fields_parse():
    from app import reading
    assert reading.parse_ledger_fact("the company | Cash Balance | $200,000 (p. 1) | June 30, 2030") == {
        "subject": "the company", "attribute": "cash balance", "value": "$200,000 (p. 1)",
        "as_of": "June 30, 2030", "quote": ""}
    assert reading.parse_ledger_fact("no pipes here") is None
    it = reading.parse_open_item("resolved | Signed assignment provided (counsel)")
    assert it["status"] == "resolved" and it["raised_by"] == "counsel"
    assert reading.parse_open_item("raised | Reconciliation outstanding (p. 1)")["raised_by"] == ""


def test_reading_fails_loudly_when_no_card_at_all():
    import pytest
    from app import reading
    todo = [{"file_id": str(i), "chunks": ["x"]} for i in range(3)]
    with pytest.raises(RuntimeError, match="no fact card"):
        reading._finalize("job", todo, {}, [ValueError("400 grammar too large")], True, reading._new_stats())


def test_page_refs_and_periods():
    assert ledger.clean_value("$211,810 (p. 10)") == "$211,810"
    assert ledger._value_key("$211,810 (p. 10)") == ledger._value_key("$211,810 (p. 7)")
    assert ledger._period("revenue", "FY2027", "$1.9M") == "2027"
    assert ledger._period("cash balance", "June 30, 2030", "$5") == ""
    files = [{"id": i, "digest": {"ledger_facts": [lf]}} for i, lf in enumerate([
        {"subject": "the company", "attribute": "revenue", "value": "$1.3M (p. 7)", "as_of": "2022"},
        {"subject": "the company", "attribute": "revenue", "value": "$83.6M (p. 1)", "as_of": "2032"}])]
    reg = {str(i): {"path": f"d{i}.pdf", "doc_date": "", "authority": 4, "tags": []} for i in range(2)}
    facts = ledger.resolve(ledger.collect(files, reg, set()))
    assert len(facts) == 2 and all(f["status"] == "agreed" for f in facts)
