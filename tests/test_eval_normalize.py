from eval.normalize import key_value_present, numbers


def test_money_formats_match():
    assert key_value_present("$256,500", "combined balances of about $256.5K at month end")
    assert key_value_present("$1.97 million", "a backlog of $1,970,000")
    assert key_value_present("$9.0 million", "a $9M pre-money cap")
    assert not key_value_present("$5.14", "about $5.26 per share")


def test_truncated_figure_is_prefix_match():
    assert key_value_present("$256,5", "cash of $256,528 across both accounts")
    assert not key_value_present("$256,5", "cash of $206,528")


def test_percent_and_multiple_units_do_not_cross():
    assert key_value_present("40%", "about 40% of patients")
    assert not key_value_present("40%", "40 clinics")
    assert key_value_present("7.5x", "a 7.5x multiple")


def test_dates_and_text():
    assert key_value_present("October 27, 2026", "the Oct. 27, 2026 cap table")
    assert key_value_present("Diamond Law", "counsel (diamond law) confirmed")
    assert not key_value_present("Diamond Law", "counsel confirmed")


def test_numbers_parses_scales():
    vals = [v for v, _ in numbers("$2.84 million and 1,600 OTPs and 63.5%")]
    assert 2_840_000 in vals and 1600 in vals and 63.5 in vals


def test_guard_downgrades_full_without_numeric_key_values():
    from eval.score_report import _guard
    base = {"id": "X", "verdict": "full", "score": 1.0, "reason": "ok",
            "hints": {"not_located": ["$15.8", "framing phrase"]}}
    assert _guard(base)["verdict"] == "partial"
    ok = {**base, "hints": {"not_located": ["framing phrase"]}}
    assert _guard(ok)["verdict"] == "full"
    assert _guard({**base, "verdict": "missing"})["verdict"] == "missing"
