"""Calculator tests. Fixture values live here only (tests/), never in calc/."""
import datetime as dt

import pytest

from calc import Note, accrued_interest, cap_price, current_cash, priced_round, runway, capital_raised

D = dt.date
FD = 7_698_766
CAP = 9_000_000
RATE = 0.06
CONVERSION = D(2027, 8, 1)
NOTES = [Note(50_000, D(2025, 7, 9), RATE), Note(50_000, D(2025, 7, 17), RATE), Note(30_000, D(2025, 7, 25), RATE),
         Note(25_000, D(2025, 8, 14), RATE), Note(50_000, D(2025, 12, 29), RATE), Note(25_000, D(2026, 8, 26), RATE),
         Note(50_000, D(2026, 9, 22), RATE), Note(720_000, D(2026, 12, 30), RATE, assumed=True)]


def test_cap_price():
    assert cap_price(CAP, FD) == pytest.approx(1.169, abs=5e-4)


def test_series_a_price_with_interest_and_warrants():
    r = priced_round(45_000_000, FD, NOTES, CONVERSION, CAP, discount=0.20,
                     warrant_coverage=0.25, warrant_covered_principal=750_000)
    assert r.note_principal + r.note_interest == pytest.approx(1_052_959, abs=5)
    assert r.note_conversion_shares == pytest.approx(900_720, abs=5)
    assert r.warrant_shares == pytest.approx(160_391, abs=5)
    assert r.share_base == pytest.approx(8_759_877, abs=10)
    assert r.price_per_share == pytest.approx(5.137, abs=5e-4)
    assert r.step_up_from_conversion == pytest.approx(4.39, abs=0.01)
    assert "8,759,877" in r.components()


def test_dropping_interest_and_warrants_gives_the_old_wrong_figure():
    r = priced_round(45_000_000, FD, NOTES, CONVERSION, CAP, discount=0.20,
                     warrant_coverage=0.25, warrant_covered_principal=750_000,
                     include_interest=False, include_warrants=False)
    assert r.price_per_share == pytest.approx(5.261, abs=5e-4)
    assert "accrued interest excluded" in r.assumptions and "warrant shares excluded" in r.assumptions


def test_discount_binds_when_round_price_is_low():
    # A low pre-money makes (1 - discount) x round price fall below the cap price.
    r = priced_round(3_000_000, FD, NOTES, CONVERSION, CAP, discount=0.20)
    assert r.conversion_price == pytest.approx(0.8 * r.price_per_share, rel=1e-6)
    assert r.conversion_price < cap_price(CAP, FD)


def test_simple_interest_actual_365():
    assert accrued_interest(Note(50_000, D(2025, 7, 9), RATE), CONVERSION) == pytest.approx(50_000 * 0.06 * 753 / 365)


def test_current_cash_sums_all_accounts_at_latest_statements():
    st = [{"account": "operating", "date": D(2026, 7, 31), "balance": 180_000},
          {"account": "operating", "date": D(2026, 8, 31), "balance": 206_528},
          {"account": "reserve", "date": D(2026, 7, 31), "balance": 50_000},
          {"account": "reserve", "date": D(2026, 8, 31), "balance": 50_000}]
    c = current_cash(st)
    assert c["total"] == 256_528 and c["as_of"] == D(2026, 8, 31) and not c["stale_accounts"]


def test_runway_low_point_and_cash_out():
    s = [(D(2027, m, 1), c) for m, c in [(5, 400_000), (6, 260_000), (7, 200_000), (8, -50_000), (9, -120_000)]]
    r = runway(s)
    assert r["low"] == -120_000 and r["cash_out_month"] == D(2027, 8, 1)


def test_capital_raised_by_program():
    r = capital_raised([{"amount": 7.0e6, "program": "prior program"}, {"amount": 2.84e6, "program": "grants"},
                        {"amount": 0.28e6, "program": "notes"}])
    assert r["total"] == pytest.approx(10.12e6) and list(r["by_program"])[0] == "prior program"
