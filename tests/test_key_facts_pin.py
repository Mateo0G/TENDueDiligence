"""Computed figures are pinned onto the Key Facts sheet; the model's own
derived per-share figures that disagree with them are dropped."""
from app import structured


def test_pin_computed_keeps_one_price():
    sf = {"facts": ["Series Seed price paid per share: $1.200 (per ledger.xlsx).",
                    "COMPUTED: Series A at $45.0M pre-money implies about $5.14 per share = $45.0M / 8,750,000 "
                    "pre-money fully diluted shares; a 4.4x step-up from the $1.169 conversion price."]}
    kf = {"company_profile": "x", "conflicts": [], "missing_documents": [], "facts": [
        {"topic": "deal_terms", "fact": "Implied Series A price ~$5.85 per share ($45M / 7.69M shares)",
         "sources": ["model.xlsx"], "as_of": ""},
        {"topic": "deal_terms", "fact": "Implied Series A price about $5.14 per share", "sources": ["m"], "as_of": ""},
        {"topic": "financial", "fact": "Cash $200,000.50 at June 30", "sources": ["bank.pdf"], "as_of": ""},
        {"topic": "deal_terms", "fact": "Seed notes carry a $9.0M cap", "sources": ["note.pdf"], "as_of": ""}]}
    out = structured.pin_computed(kf, sf)
    texts = [f["fact"] for f in out["facts"]]
    assert texts[0].startswith("Series A at $45.0M pre-money implies about $5.14 per share")
    assert not any("$5.85" in t for t in texts) and out["dropped_derived"][0].startswith("Implied Series A price ~$5.85")
    assert "Implied Series A price about $5.14 per share" in texts  # agrees with the computed figure
    assert "Cash $200,000.50 at June 30" in texts and "Seed notes carry a $9.0M cap" in texts
    assert len(out["facts"]) == 4  # only the COMPUTED line is pinned, not the parsed price


def test_pin_computed_without_computed_facts_is_a_no_op():
    kf = {"facts": [{"topic": "deal_terms", "fact": "Implied price $3.10 per share", "sources": [], "as_of": ""}]}
    assert structured.pin_computed(kf, {"facts": ["Funding round Seed: $1.0M"]}) == kf
    assert structured.pin_computed({"error": "x"}, {"facts": ["COMPUTED: a"]}) == {"error": "x"}


def test_quoted_terms_are_not_dropped():
    sf = {"facts": ["COMPUTED: Series A at $45.0M pre-money implies about $5.14 per share; a 4.4x step-up."]}
    kf = {"facts": [{"topic": "deal_terms", "fact": "Warrant coverage 25% of note amount divided by the conversion "
                     "price per share, $0.01 exercise price", "sources": [], "as_of": ""}]}
    out = structured.pin_computed(kf, sf)
    assert out["dropped_derived"] == [] and len(out["facts"]) == 2
