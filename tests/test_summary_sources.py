"""Executive summary traceability (2.9). Synthetic data only."""
from app import summary_sources as ss


def test_strip_markers_records_ids_and_cleans_text():
    blocks = [
        {"type": "paragraph", "text": "Cash was $200,000 at June 30, 2030 [[L1,S:financial.historical]]. "
                                      "The Team considers the plan credible. Revenue was $1.2 million in 2029."},
        {"type": "bullets", "items": ["Pool of 1,000,000 shares [[C2]]"], "numbered": False},
        {"type": "table", "headers": ["a"], "rows": [["$5 [[C1]]"]], "caption": ""},
    ]
    out, sources = ss.strip_markers(blocks)
    text = out[0]["text"]
    assert "[[" not in text and "Cash was $200,000 at June 30, 2030." in text
    assert out[1]["items"][0] == "Pool of 1,000,000 shares" and out[2]["rows"][0][0] == "$5"
    assert {"sentence": "Cash was $200,000 at June 30, 2030.", "ids": ["L1", "S:financial.historical"]} in sources
    assert ss.untraced(sources) == ["Revenue was $1.2 million in 2029."]  # factual, no ids
    assert not any(s["sentence"].startswith("The Team considers") for s in sources)  # no figure, no ids


def test_headline_facts_ids():
    job = {"structured_facts": {"facts": ["COMPUTED: price $1.000."], "ledger": {"facts": [
        {"subject": "company", "attribute": "cash balance", "value": "$200,000", "as_of": "2030-06-30",
         "source": "bank.pdf", "authority": 5, "status": "agreed", "n_sources": 1}]}},
           "rosters": {"register": {"people": [{"name": "Bo Chan", "roles": [
               {"role": "board observer", "source": "ira.pdf", "date": "", "ended": False}], "signs_for": []}]}}}
    facts = dict(ss.headline_facts(job))
    assert facts["C1"] == "COMPUTED: price $1.000."
    assert facts["L1"].startswith("company cash balance: $200,000")
    assert facts["R1"] == "Bo Chan: board observer (ira.pdf)"
    assert ss.render_headline_facts(list(facts.items())).startswith("### Headline facts")
