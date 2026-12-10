"""Financing arithmetic, done in code so reports never depend on a model's
mental math (or an unstated share-base convention).

Conventions (stated next to every figure the report prints):
- Cap price = valuation cap / pre-money fully diluted shares.
- Note conversion shares = (principal + simple interest accrued to the
  assumed conversion date) / conversion price, where the conversion price
  is the lesser of the cap price and (1 - discount) x the new round's price.
- Warrant shares = coverage % x covered principal / conversion price.
- Priced-round price = pre-money / (current FD + note conversion shares
  + warrant shares [+ pool top-up]); the share base and each component are
  returned so they can be printed next to the price.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Note:
    principal: float
    issue_date: dt.date
    rate: float                 # annual simple interest, e.g. 0.06
    holder: str = ""
    assumed: bool = False       # an unsold amount assumed to be issued (not an actual note)


def cap_price(cap: float, fully_diluted: float) -> float:
    return cap / fully_diluted


def accrued_interest(note: Note, to_date: dt.date, day_count: int = 365) -> float:
    """Simple interest, actual days / day_count, from issue to `to_date`."""
    days = max((to_date - note.issue_date).days, 0)
    return note.principal * note.rate * days / day_count


def conversion_price(cap_px: float, discount: float | None = None, round_price: float | None = None) -> float:
    if discount is None or round_price is None:
        return cap_px
    return min(cap_px, (1 - discount) * round_price)


def step_up(new_price: float, old_price: float) -> float:
    return new_price / old_price


@dataclass
class RoundResult:
    pre_money: float
    price_per_share: float
    conversion_price: float
    cap_price: float
    share_base: float
    current_fully_diluted: float
    note_principal: float
    note_interest: float
    note_conversion_shares: float
    warrant_shares: float
    pool_top_up: float
    conversion_date: dt.date
    step_up_from_conversion: float
    assumptions: list[str] = field(default_factory=list)

    def components(self) -> str:
        d = self.conversion_date
        parts = [f"{self.current_fully_diluted:,.0f} current fully diluted",
                 f"{self.note_conversion_shares:,.0f} note conversion shares "
                 f"(${self.note_principal:,.0f} principal + ${self.note_interest:,.0f} interest to "
                 f"{d.strftime('%B')} {d.day}, {d.year} at ${self.conversion_price:.3f})"]
        if self.warrant_shares:
            parts.append(f"{self.warrant_shares:,.0f} warrant shares")
        if self.pool_top_up:
            parts.append(f"{self.pool_top_up:,.0f} pool top-up")
        return " + ".join(parts) + f" = {self.share_base:,.0f}"


def priced_round(pre_money: float, fully_diluted: float, notes: list[Note], conversion_date: dt.date,
                 cap: float, discount: float | None = None, warrant_coverage: float | None = None,
                 warrant_covered_principal: float | None = None, pool_top_up: float = 0.0,
                 include_interest: bool = True, include_warrants: bool = True) -> RoundResult:
    """Price per share of the next priced round, converting the notes.

    The conversion price can depend on the round price (discount), which
    depends on the conversion shares: solved by fixed-point iteration."""
    cap_px = cap_price(cap, fully_diluted)
    principal = sum(n.principal for n in notes)
    interest = sum(accrued_interest(n, conversion_date) for n in notes) if include_interest else 0.0
    covered = min(principal, warrant_covered_principal) if warrant_covered_principal is not None else principal
    conv_px = cap_px
    price = None
    for _ in range(50):
        conv_shares = (principal + interest) / conv_px
        w_shares = (warrant_coverage * covered / conv_px) if (include_warrants and warrant_coverage) else 0.0
        base = fully_diluted + conv_shares + w_shares + pool_top_up
        price = pre_money / base
        new_conv = conversion_price(cap_px, discount, price)
        if abs(new_conv - conv_px) < 1e-9:
            break
        conv_px = new_conv
    assumptions = [f"conversion on {conversion_date.isoformat()}"]
    if any(n.assumed for n in notes):
        assumptions.append("unsold principal assumed issued on the round's scheduled close date")
    if not include_interest:
        assumptions.append("accrued interest excluded")
    if not (include_warrants and warrant_coverage):
        assumptions.append("warrant shares excluded")
    return RoundResult(pre_money=pre_money, price_per_share=price, conversion_price=conv_px, cap_price=cap_px,
                       share_base=base, current_fully_diluted=fully_diluted, note_principal=principal,
                       note_interest=interest, note_conversion_shares=conv_shares, warrant_shares=w_shares,
                       pool_top_up=pool_top_up, conversion_date=conversion_date,
                       step_up_from_conversion=price / conv_px, assumptions=assumptions)


def ownership_after(holder_shares: float, share_base: float, new_money: float, price: float) -> float:
    """A holder's fraction of the post-money fully diluted shares."""
    return holder_shares / (share_base + new_money / price)
