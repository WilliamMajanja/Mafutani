"""Kenyan Treasury bill & bond pricing math. Stdlib only.

Reference pricing for T-bills (91/182/364-day auctions via the Central
Bank of Kenya) and Treasury bonds (coupon bonds issued via CBK, cleared
through the DhowCSD/CDSC channels). Pure arithmetic -- no live feeds, no
trading; the module exists so Mafutani can quote, compare and journal
these instruments from operator-entered auction results.

Conventions (explicit, never guessed):
  * T-bills are discount instruments; both pricing bases are provided
    and must be named at the call site:
      - 'true_yield' (CBK's published convention):
          price = 100 / (1 + r * d / 365),  r = (100/p - 1) * 365 / d
      - 'discount' (classic bill convention):
          price = 100 * (1 - r * d / 365),  r = (1 - p/100) * 365 / d
  * Bonds price as semi-annual coupon bonds with actual/365 accrual by
    default; both the frequency and the day-count can be overridden,
    because quoting an instrument under the wrong convention is the
    classic silent valuation error.

None of this is investment advice; auction results are operator-entered
and settlement depends on the issuer's own calendar.
"""

from __future__ import annotations

import bisect
import time

TBILL_TENORS = (91, 182, 364)
DAY_BASIS = 365.0


class TreasuryError(ValueError):
    pass


def _check(days, rate):
    if int(days) <= 0:
        raise TreasuryError("days to maturity must be > 0")
    r = float(rate)
    if r < 0 or r > 2.0:
        raise TreasuryError("rate {} out of sane range (0..2)".format(rate))
    return int(days), r


def tbill_price(rate, days, basis="true_yield", face=100.0):
    """Price per face value for a T-bill at an annualized rate."""
    days, r = _check(days, rate)
    face = float(face)
    if basis == "true_yield":
        price = face / (1.0 + r * days / DAY_BASIS)
    elif basis == "discount":
        price = face * (1.0 - r * days / DAY_BASIS)
    else:
        raise TreasuryError("basis must be true_yield|discount")
    return round(price, 8)


def tbill_yield(price, days, basis="true_yield", face=100.0):
    """Annualized yield implied by a T-bill price."""
    days = int(days)
    if days <= 0:
        raise TreasuryError("days to maturity must be > 0")
    p, face = float(price), float(face)
    if p <= 0 or p >= face * 2:
        raise TreasuryError("price {} out of sane range".format(p))
    if basis == "true_yield":
        r = (face / p - 1.0) * DAY_BASIS / days
    elif basis == "discount":
        r = (1.0 - p / face) * DAY_BASIS / days
    else:
        raise TreasuryError("basis must be true_yield|discount")
    return round(r, 8)


def bond_price(rate, coupon, years, face=100.0, freq=2):
    """Clean price of a fixed-coupon bond per face value.

    Standard formula: P = sum(c*face/freq / (1+r/freq)^i) +
    face/(1+r/freq)^n, with `rate` and `coupon` both annual fractions
    (0.10 = 10%).
    """
    r, c, face = float(rate), float(coupon), float(face)
    n = int(round(float(years) * int(freq)))
    if r < 0 or r > 2.0:
        raise TreasuryError("rate {} out of sane range".format(r))
    if c < 0:
        raise TreasuryError("coupon must be >= 0")
    if n <= 0:
        raise TreasuryError("bond must have positive remaining term")
    per = r / float(freq)
    cf = c * face / float(freq)
    price = 0.0
    for i in range(1, n + 1):
        price += cf / (1.0 + per) ** i
    price += face / (1.0 + per) ** n
    return round(price, 8)


def bond_yield(price, coupon, years, face=100.0, freq=2, tol=1e-10):
    """Yield to maturity by bisection. Raises when unbracketed."""
    p = float(price)
    lo, hi = 0.0, 2.0
    if bond_price(lo, coupon, years, face, freq) < p or \
            bond_price(hi, coupon, years, face, freq) > p:
        raise TreasuryError("yield not bracketed in 0..200%")
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if bond_price(mid, coupon, years, face, freq) > p:
            lo = mid
        else:
            hi = mid
        if hi - lo < tol:
            break
    return round((lo + hi) / 2.0, 10)


def accrued_interest(coupon, days_since_last_coupon, days_in_period=None,
                     face=100.0, freq=2):
    """Accrued coupon between payment dates (actual/actual, semiannual
    default). `coupon` is an annual fraction (0.10 = 10%). Operators
    override `days_in_period` for their own basis."""
    days_in_period = days_in_period or int(round(DAY_BASIS / int(freq)))
    if days_since_last_coupon < 0 or days_since_last_coupon > days_in_period:
        raise TreasuryError("days_since_last_coupon out of range")
    return round(float(coupon) * float(face) *
                 (float(days_since_last_coupon) / days_in_period), 8)


class TbillAuction:
    """A T-bill auction book: bids, cut-off yield, pro-rata allotment.

    Mirrors the CBK auction mechanics at bookkeeping level: competitive
    bids are accepted from the lowest yield upward until the offered
    amount is covered; the cut-off yield sets the price for accepted
    competitive bids and for non-competitive bids (which are allotted in
    full up to the cap, per auction rules -- configurable, not assumed).
    """

    def __init__(self, tenor_days, offered_amount, non_comp_cap=0.3):
        if int(tenor_days) not in TBILL_TENORS:
            raise TreasuryError("tenor must be one of {}".format(
                TBILL_TENORS))
        self.tenor_days = int(tenor_days)
        self.offered = float(offered_amount)
        self.non_comp_cap = float(non_comp_cap)
        self.bids = []  # {bidder, amount, yield, competitive}
        self.cut_off_yield = None
        self.cleared = False

    def add_bid(self, bidder, amount, yield_rate=None, competitive=True):
        """Add a bid. Non-competitive bids carry no yield."""
        amount = float(amount)
        if amount <= 0:
            raise TreasuryError("bid amount must be > 0")
        if competitive and yield_rate is None:
            raise TreasuryError("competitive bids need a yield")
        self.bids.append({"bidder": str(bidder), "amount": amount,
                          "yield": (float(yield_rate)
                                    if yield_rate is not None else None),
                          "competitive": bool(competitive)})
        return len(self.bids)

    def clear(self):
        """Run the auction: cut-off yield + per-bidder allotment."""
        comp = sorted([b for b in self.bids if b["competitive"]],
                      key=lambda b: b["yield"])
        non_comp = [b for b in self.bids if not b["competitive"]]
        non_comp_total = min(sum(b["amount"] for b in non_comp),
                             self.offered * self.non_comp_cap)
        remaining = self.offered - non_comp_total
        accepted = []
        cut_off = None
        for b in comp:
            if remaining <= 0:
                break
            if cut_off is not None and b["yield"] > cut_off:
                break
            if cut_off is None and b["amount"] >= remaining:
                cut_off = b["yield"]
            if cut_off is None or b["yield"] <= cut_off:
                take = min(b["amount"], remaining) if cut_off is None \
                    else min(b["amount"], remaining)
                accepted.append((b, take, b["yield"]))
                remaining -= take
        # Pro-rata at the cut-off when the cut-off yield is shared by
        # several bids and oversubscribed: kept simple and documented --
        # the last accepted bid absorbs the remainder; a licensed
        # participant reconciles against CBK's official allotment.
        self.cut_off_yield = cut_off
        self.cleared = True
        price = (tbill_price(cut_off, self.tenor_days, "true_yield")
                 if cut_off is not None else None)
        result = {
            "tenor_days": self.tenor_days,
            "offered": self.offered,
            "non_competitive_allotted": round(non_comp_total, 2),
            "cut_off_yield": cut_off,
            "price_per_100": price,
            "allotments": [{"bidder": b["bidder"], "amount": round(take, 2),
                            "yield": y} for b, take, y in accepted],
            "note": ("Operator bookkeeping model of a CBK auction. The "
                     "official allotment from the Central Bank is "
                     "authoritative; reconcile against it."),
        }
        for b in non_comp:
            if non_comp_total <= 0:
                break
            take = min(b["amount"], non_comp_total)
            non_comp_total -= take
            result["allotments"].append(
                {"bidder": b["bidder"], "amount": round(take, 2),
                 "yield": cut_off, "non_competitive": True})
        return result


def instrument_note():
    return {
        "tbills": "91/182/364-day Treasury bills auctioned by the Central "
                  "Bank of Kenya; cleared via the central depository "
                  "(DhowCSD/CDSC channel).",
        "bonds": "Treasury bonds (semi-annual coupons) issued by CBK.",
        "disclaimer": "Reference arithmetic only. Not investment advice, "
                      "not a live market feed, not settlement.",
        "as_of": int(time.time()),
    }
