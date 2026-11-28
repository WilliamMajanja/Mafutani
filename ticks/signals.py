"""Microstructure & regime scoring on rolling tick windows. Stdlib only.

This is the intelligence core that runs on CPU everywhere and can be
accelerated by the Hailo sidecar on the edge node: the *features* are
identical either way, so a Hailo-accelerated model and the CPU fallback
score the same inputs and the terminal can always show a basis for every
number.

Scores are advisory risk signals for Scalp Lab and the Heatmap. They are
explicitly NOT execution inputs: nothing here touches order routing, and
the deterministic risk limits / human confirmation gates stay the only
things that can.

Per-symbol rolling state (bounded by construction -- a deque per tracked
symbol, capped at `window`):
  * spread_bps          current top-of-book spread in bps of mid
  * spread_blowout      spread vs its own rolling median, in multiples
  * tick_velocity       ticks/second over the window
  * vol_regime          calm | normal | volatile, from realized log-return
                        sigma over the window
  * vol_ratio           current sigma / longer-horizon sigma (regime shift)
"""

from __future__ import annotations

import collections
import math
import time

from .schema import mid, spread_bps

REGIMES = ("calm", "normal", "volatile")

#: Fallback thresholds, used only when a symbol has too little history to
#: estimate its own distribution (same discipline as engines/tails.py).
FALLBACK = {
    "blowout_multiple": 3.0,
    "volatile_sigma": 0.0015,
    "velocity_hi": 20.0,
}


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if n == 0:
        return 0.0
    if n % 2:
        return xs[n // 2]
    return (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def _sigma(values):
    if not values:
        return 0.0
    mu = sum(values) / len(values)
    var = sum((v - mu) ** 2 for v in values) / len(values)
    return math.sqrt(var)


class MicrostructureScorer:
    """Rolling per-symbol microstructure features with bounded memory."""

    def __init__(self, window=120, long_window=600, max_symbols=256):
        self.window = max(8, int(window))
        self.long_window = max(self.window, int(long_window))
        self.max_symbols = int(max_symbols)
        self._ticks = {}       # symbol -> deque of tick dicts
        self._prices = {}      # symbol -> deque of (ts_ns, mid)
        self._last_score = {}  # symbol -> latest score dict

    def _deque_for(self, sym):
        dq = self._ticks.get(sym)
        if dq is None:
            if len(self._ticks) >= self.max_symbols:
                # Shed the quietest symbol: a bounded registry matters more
                # than remembering an instrument nobody trades.
                oldest = min(self._ticks, key=lambda s: (
                    self._ticks[s][-1].get("ingest_ts_ns", 0)
                    if self._ticks[s] else 0))
                self._ticks.pop(oldest, None)
                self._prices.pop(oldest, None)
            dq = collections.deque(maxlen=self.window)
            self._ticks[sym] = dq
            self._prices[sym] = collections.deque(maxlen=self.long_window)
        return dq

    def on_tick(self, tick):
        """Ingest one tick; returns the new score for its symbol or None
        when the symbol is unscoreable (no mid price)."""
        sym = tick.get("symbol")
        if not sym:
            return None
        px = mid(tick)
        if px <= 0:
            return None
        self._deque_for(sym).append(tick)
        self._prices[sym].append((tick.get("ingest_ts_ns") or time.time_ns(),
                                  px))
        score = self.score(sym)
        self._last_score[sym] = score
        return score

    def score(self, sym):
        """Feature vector for one symbol from its rolling window."""
        ticks = self._ticks.get(sym)
        prices = self._prices.get(sym)
        if not ticks or not prices:
            return None
        latest = ticks[-1]
        spread = spread_bps(latest)
        spreads = [spread_bps(t) for t in ticks if spread_bps(t) is not None]
        med = _median(spreads) if spreads else 0.0
        blowout = (spread / med) if (spread and med) else 1.0
        # tick velocity: ticks/sec across the window's time span
        first_ts = ticks[0].get("ingest_ts_ns") or 0
        last_ts = latest.get("ingest_ts_ns") or 0
        span = (last_ts - first_ts) / 1e9
        velocity = (len(ticks) - 1) / span if span > 0 else 0.0
        # realized sigma from log mids over the window
        rets = []
        prev = None
        for _ts, px in list(prices)[-self.window:]:
            if prev is not None and prev > 0 and px > 0:
                rets.append(math.log(px / prev))
            prev = px
        sigma = _sigma(rets)
        long_rets = []
        prev = None
        for _ts, px in prices:
            if prev is not None and prev > 0 and px > 0:
                long_rets.append(math.log(px / prev))
            prev = px
        long_sigma = _sigma(long_rets)
        vol_ratio = (sigma / long_sigma) if long_sigma > 0 else 1.0
        regime = "calm"
        if sigma >= FALLBACK["volatile_sigma"] or vol_ratio >= 2.0:
            regime = "volatile"
        elif sigma >= FALLBACK["volatile_sigma"] / 3.0:
            regime = "normal"
        return {
            "symbol": sym,
            "spread_bps": round(spread or 0.0, 3),
            "spread_blowout": round(blowout, 2),
            "tick_velocity": round(velocity, 2),
            "sigma": sigma,
            "vol_regime": regime,
            "vol_ratio": round(vol_ratio, 2),
            "n_ticks": len(ticks),
            "flags": self._flags(spread, blowout, velocity, regime, vol_ratio),
        }

    @staticmethod
    def _flags(spread, blowout, velocity, regime, vol_ratio):
        flags = []
        if blowout and blowout >= FALLBACK["blowout_multiple"]:
            flags.append("spread_blowout")
        if velocity and velocity >= FALLBACK["velocity_hi"]:
            flags.append("tick_velocity_high")
        if regime == "volatile":
            flags.append("volatile_regime")
        if vol_ratio and vol_ratio >= 2.0:
            flags.append("regime_shift")
        return flags

    def last(self, symbol=None):
        """Latest score(s): dict per symbol, or one score for one symbol."""
        if symbol:
            return self._last_score.get(str(symbol).upper())
        return dict(self._last_score)


class SentimentScorer:
    """Local, lexicon-based headline sentiment tagging. Stdlib only.

    Zero cloud AI lock-in: this scores news headlines on the edge node
    without any paid LLM API. It is a *bag-of-words polarity* scorer --
    directional, bounded, and honest about what it is. The Hailo sidecar
    can replace the backend with a HEF-compiled model later; the interface
    (text in, {-1..1} score + basis out) is the contract.
    """

    POSITIVE = ("surge", "soar", "rally", "beat", "growth", "bull", "bullish",
                "gain", "record", "upgrade", "breakout", "strong", "boost",
                "adoption", "win", "profit", "recovery", "expand", "jump",
                "rise", "high", "approve", "partnership")
    NEGATIVE = ("plunge", "crash", "fall", "miss", "loss", "bear", "bearish",
                "downgrade", "recession", "weak", "cut", "fraud", "collapse",
                "decline", "drop", "low", "risk", "ban", "lawsuit", "hack",
                "selloff", "fear", "warning", "default", "war", "crisis")

    def __init__(self):
        self._pos = set(self.POSITIVE)
        self._neg = set(self.NEGATIVE)

    def score(self, text):
        words = str(text or "").lower().split()
        pos = sum(1 for w in words if w in self._pos)
        neg = sum(1 for w in words if w in self._neg)
        total = pos + neg
        if total == 0:
            score = 0.0
        else:
            score = round((pos - neg) / total, 2)
        label = "positive" if score > 0.15 else ("negative" if score < -0.15
                                                  else "neutral")
        return {
            "score": score,
            "label": label,
            "basis": "local-lexicon",
            "positives": pos,
            "negatives": neg,
            "note": ("Local lexicon polarity, not investment advice and not "
                     "an external sentiment feed."),
        }

    def score_headlines(self, items):
        """Score a batch: [{headline, id, ...}] -> same items + sentiment."""
        out = []
        for item in items or []:
            row = dict(item)
            row["sentiment"] = self.score(row.get("headline")
                                          or row.get("title") or "")
            out.append(row)
        return out
