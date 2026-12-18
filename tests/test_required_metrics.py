"""Required-metrics schema (2.6). Synthetic ledger only."""
from app import required_metrics as rm


def _fact(attr, value, source="bank.pdf", authority=5, status="agreed", as_of="2030-06-30", subject="company"):
    return {"subject": subject, "attribute": attr, "value": value, "as_of": as_of, "source": source,
            "authority": authority, "status": status, "n_sources": 1}


LEDGER = {"facts": [_fact("cash balance", "$256,500"), _fact("headcount", "4 full-time employees"),
                    _fact("cash balance", "$300,000", source="deck.pdf", authority=2, as_of="2030-09-01")]}


def test_config_is_generic_and_complete():
    cfg = rm.load()
    for rep in ("financial", "commercial", "hr", "ip", "corp_legal", "contracts", "scitech", "regulatory",
                "competition", "exit_report"):
        assert cfg.get(rep), rep
    assert any(m.get("headline") for m in rm.metrics_for("executive_summary"))


def test_render_prefills_ledger_values_best_first():
    text = rm.render("financial", LEDGER)
    assert "Latest cash balance" in text and "$256,500 (as of 2030-06-30, per bank.pdf)" in text
    assert text.index("$256,500") < text.index("$300,000")
    assert "not in data room" not in text and "Open Items" in text   # gaps go to Open Items, not the prose


def test_unsourced_metrics_listed_for_open_items():
    text = rm.render_unsourced(LEDGER)
    assert "Required metrics with no source" in text
    assert "Latest cash balance" not in text            # the ledger has it
    assert "Headcount" not in text and "- ip: Trademarks" in text


def test_tokens_and_checks():
    assert rm._token("$256,500") == "256,500"
    assert rm._token("4 full-time employees") is None
    assert rm._token("fiscal 2030") is None
    assert rm._token("$1.2 million") == "1.2"
    checks = rm.check_items("financial", LEDGER)
    assert checks and checks[0]["token"] == "256,500" and "bank.pdf" in checks[0]["fact"]
    assert any(c["token"] == "256,500" for c in rm.check_items("executive_summary", LEDGER))
