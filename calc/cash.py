"""Cash, runway and capital-raised arithmetic."""
from __future__ import annotations

import datetime as dt
from collections import defaultdict


def current_cash(statements: list[dict]) -> dict:
    """Total cash = the sum of every account's balance on its latest
    statement. statements: [{"account", "date" (date), "balance"}].
    An account whose balance did not change between statements is still
    cash -- it is added, never dropped or flagged instead of reported."""
    latest: dict[str, dict] = {}
    for s in statements:
        a = s["account"]
        if a not in latest or s["date"] > latest[a]["date"]:
            latest[a] = s
    as_of = max((s["date"] for s in latest.values()), default=None)
    return {"total": sum(s["balance"] for s in latest.values()), "as_of": as_of,
            "accounts": {a: {"balance": s["balance"], "date": s["date"]} for a, s in sorted(latest.items())},
            "stale_accounts": sorted(a for a, s in latest.items() if as_of and s["date"] < as_of)}


def runway(monthly_cash: list[tuple[dt.date, float]]) -> dict:
    """Cash low point and month, and the first month cash goes below zero,
    from a monthly ending-cash series."""
    if not monthly_cash:
        return {"low": None, "low_month": None, "cash_out_month": None}
    series = sorted(monthly_cash)
    low_month, low = min(series, key=lambda x: x[1])
    out = next((m for m, c in series if c < 0), None)
    return {"low": low, "low_month": low_month, "cash_out_month": out}


def months_of_runway(cash: float, monthly_burn: float) -> float | None:
    return None if monthly_burn <= 0 else cash / monthly_burn


def capital_raised(items: list[dict]) -> dict:
    """Total raised to date and the split by program/use.
    items: [{"amount", "program"}]."""
    by = defaultdict(float)
    for i in items:
        by[i.get("program") or "unallocated"] += i["amount"]
    return {"total": sum(by.values()), "by_program": dict(sorted(by.items(), key=lambda x: -x[1]))}
