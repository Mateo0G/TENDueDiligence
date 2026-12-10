"""Cross-section consistency (2.10): grouping and decisions, no model calls."""
from app import consistency as cons
from app import ledger


OWN = ledger._own_names(["Acme Robotics"])


def _c(cid, subject, attr, value, kind="report", as_of=""):
    return {"id": cid, "subject": subject, "attribute": attr, "value": value, "kind": kind, "as_of": as_of}


SENT = {f"s{i}": {"section_key": k, "sentence": "x", "path": [0, "text"], "unit": "x"}
        for i, k in enumerate(["financial.proforma", "executive_summary.financial", "corp_legal.deal",
                               "financial.historical", "hr.team", "ip.dates"])}


def test_authority_line_wins_and_fixes_only_the_others():
    out = cons.compare([
        _c("A0", "Series A", "price per share", "$5.14", kind="authority"),
        _c("s0", "Series A", "price per share", "$5.14"),
        _c("s1", "Series A", "price per share", "$5.26"),
    ], SENT, None, OWN)
    assert len(out["conflicts"]) == 1 and out["conflicts"][0]["resolved"]
    assert [f["id"] for f in out["fixes"]] == ["s1"] and "$5.14" in out["fixes"][0]["fix"]


def test_different_dates_are_not_conflicts_and_majority_is_report_only():
    out = cons.compare([
        _c("s0", "the company", "cash balance", "$200,000", as_of="June 30, 2030"),
        _c("s3", "Acme Robotics", "cash balance", "$150,000", as_of="December 31, 2029"),
    ], SENT, None, OWN)
    assert out["conflicts"] == []
    out = cons.compare([
        _c("s0", "the company", "employees", "4"), _c("s1", "company", "employees", "4"),
        _c("s4", "Acme Robotics", "employees", "5"),
    ], SENT, None, OWN)
    assert out["conflicts"][0]["majority"] == "4" and not out["conflicts"][0]["resolved"] and out["fixes"] == []


def test_same_value_tolerates_format_rounding_and_scale():
    assert cons.same_value("8-7-25", "August 7, 2025")
    assert cons.same_value("2026-07-30", "July 30, 2026")
    assert cons.same_value("$141,994.50", "$141,995")
    assert cons.same_value("52%", "52.4%")
    assert cons.same_value("$43.8M", "43,800")
    assert cons.same_value("$83.6 million", "$83.6M")
    assert cons.same_value("$280,000", "$280,000 of $1.0 million")
    assert not cons.same_value("1.1M", "750,000")
    assert not cons.same_value("$5.26", "$5.14")
    assert not cons.same_value("Q3 2027", "Q4 2026")


def test_ledger_decides_and_unresolved_gate():
    led = {"facts": [{"subject": "company", "attribute": "plan pool", "value": "1,500,000 shares",
                      "source": "plan_amendment.pdf", "status": "resolved", "authority": 5, "as_of": ""}]}
    out = cons.compare([_c("s2", "the company", "plan pool", "1,000,000"),
                        _c("s0", "the company", "plan pool", "1,500,000")], SENT, led, OWN)
    assert [f["id"] for f in out["fixes"]] == ["s2"] and "plan_amendment.pdf" in out["fixes"][0]["fix"]
    tie = cons.compare([_c("s0", "Series A", "pre-money valuation", "$40 million"),
                        _c("s1", "Series A", "pre-money valuation", "$45 million")], SENT, None, OWN)
    assert not tie["conflicts"][0]["resolved"] and tie["fixes"] == []
    assert cons.gate(tie["conflicts"])["status"] == "fail"
