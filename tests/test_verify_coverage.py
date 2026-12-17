"""Coverage check of app/verify.py: identifiers match on digits whatever
the separators; required-metric pre-fills are logged, never rewritten."""
import os

os.environ.setdefault("DATABASE_URL", "postgresql://x/y")

from app import verify  # noqa: E402


def test_identifiers_match_across_separators():
    assert verify._present("12345678", "filed as 12/345,678 on July 30")
    assert verify._present("/2030/012345", "PCT/US2030/012345 was filed")
    assert not verify._present("12345678", "reference 112345678")


def test_amounts_still_need_the_exact_figure():
    assert verify._present("2,318,450", "Year 2 was $2,318,450.")
    assert not verify._present("2,318,450", "Year 2 was about $2.3 million.")


def test_metric_prefills_are_log_only(monkeypatch):
    monkeypatch.setattr(verify.required_metrics, "check_items",
                        lambda rep, led, modules=(): [{"report": rep, "token": "123,456", "fact": "x"}])
    req = verify.required_facts({"structured_facts": {}, "rosters": {}, "key_facts": {}})
    assert req and all(r.get("log_only") for r in req)
