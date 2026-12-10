"""Note-detail parsing and warrant-term extraction on synthetic data."""
import datetime as dt
import os
from unittest import mock

import openpyxl

os.environ.setdefault("DATABASE_URL", "host=127.0.0.1 port=1")
from app import structured as st  # noqa: E402


def _wb():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Notes"])
    ws.append([])
    ws.append(["Bridge Notes 2023"])
    ws.append([None, "Issue Date", "Principal", "Interest Rate", "Maturity", "Conversion Shares"])
    ws.append(["Fund A", dt.datetime(2023, 1, 5), 100000, 0.05, dt.datetime(2025, 1, 5), 80000])
    ws.append(["Total", None, 100000])
    ws.append(["Series 2026 Notes"])
    ws.append([None, "Note Issue Date", "Note Amount", "Interest Rate (%)", "Maturity Date"])
    ws.append(["Angel B", dt.datetime(2026, 3, 1), 40000, 8, dt.datetime(2028, 3, 1)])
    ws.append(["Angel C", dt.datetime(2026, 4, 1), 60000, 8, dt.datetime(2028, 3, 1)])
    ws.append(["Total", None, 100000])
    return wb


def test_parse_note_details_groups_and_conversion_state():
    groups = st.parse_note_details(_wb())
    assert [g["label"] for g in groups] == ["Bridge Notes 2023", "Series 2026 Notes"]
    assert groups[0]["converted"] and not groups[1]["converted"]
    assert [n["principal"] for n in groups[1]["notes"]] == [40000, 60000]
    assert groups[1]["notes"][0]["rate"] == 0.08 and groups[1]["notes"][0]["date"] == "2026-03-01"


def test_note_terms_across_documents():
    pages = [
        {"source_path": "Legal/Form of Warrant.pdf", "original_filename": "w.pdf",
         "text": "the Holder may purchase Shares in an amount equal to Fifteen Percent (15%) of the Holder's "
                 "aggregate purchase amount under the Note, divided by the conversion price"},
        {"source_path": "Legal/Board Consent - Note Financing.pdf", "original_filename": "c.pdf",
         "text": "to offer a warrant to investors solely in connection with the first $500,000 of Notes sold"},
        {"source_path": "Finance/Budget.pdf", "original_filename": "b.pdf", "text": "20% coverage of costs"},
    ]
    with mock.patch.object(st.repo, "list_document_pages", return_value=pages):
        t = st.note_terms("job")
    assert t["coverage"] == 0.15 and t["covered"] == 500_000
    assert "Warrant" in t["file"] and "Consent" in t["covered_file"]


def test_next_round_fact_prints_share_base_and_basis():
    s = {"note_groups": [{"label": "Series 2026 Notes", "converted": False, "file": "cap.xlsx",
                          "notes": [{"holder": "A", "date": "2026-03-01", "principal": 400000, "rate": 0.08}]}],
         "note_terms": {"coverage": 0.2, "covered": 300000, "file": "warrant.pdf", "covered_file": "consent.pdf"}}
    cap = {"fully_diluted": 5_000_000}
    note_round = {"round": "Notes", "amount": 500_000, "pre_money": 6_000_000, "discount": 0.2,
                  "date": "2026-06-30", "file": "model.xlsx"}
    nxt = {"round": "Series A", "pre_money": 20_000_000, "date": "2027-03-01"}
    f = st._next_round_facts(s, cap, note_round, nxt, 6_000_000 / 5_000_000)[0]
    assert "pre-money fully diluted shares" in f and "warrant shares" in f and "unsold $100,000" in f
    assert "implies about $" in f and "step-up" in f


def test_cash_series_monthly_only_and_runway_fact():
    import datetime as dt
    import openpyxl
    from app import structured as st
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Forecast"
    months = [dt.datetime(2030, m, 1) for m in range(1, 9)]
    ws.append(["Base case"])
    ws.append(["$ per month", *months])
    ws.append(["Spending", *[100.0] * 8])
    ws.append(["Ending cash balance", *[500.0 - 100 * i for i in range(8)]])
    ws.append([])
    ws.append(["Annual", *[dt.datetime(2030 + i, 12, 31) for i in range(8)]])
    ws.append(["Cumulative cash balance", *[1.0] * 8])
    series = st.parse_cash_series(wb)
    assert len(series) == 1  # the annual row is skipped
    s = series[0]
    assert s["case"] == "Base case" and s["series"][0] == ("2030-01-01", 500.0)
    fact = st._cash_facts([{**s, "file": "f.xlsx"}])[0]
    assert "low point -$200 in August 2030" in fact
    assert "first falls below zero in July 2030" in fact
