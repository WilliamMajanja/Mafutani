"""Tick-to-candle aggregation. Stdlib only.

Candles are the checkpoint currency between the hot tick layer and the
relational stores (Neon on the hosted port, SQLite self-hosted): raw ticks
stay in the hot store, and only closed OHLCV bars are pushed to Neon, so
Neon sees a small, steady write rate no matter how many ticks per second
the edge node ingests.

The aggregator is deliberately a *closed-bar* machine: a candle is emitted
only once its window has ended (or on flush), so a checkpoint can never
be rewritten later. Partial (in-flight) bars are available for live
consumers via current(), but are never persisted.
"""

from __future__ import annotations

from .schema import mid


class CandleAggregator:
    """Aggregates ticks into fixed-width OHLCV candles per symbol.

    Windows are aligned to epoch: bar N covers [N*width, (N+1)*width).
    Ticks are assigned by exchange timestamp (falling back to ingest
    timestamp when the exchange timestamp is absent), which keeps replay
    and live semantics identical.
    """

    def __init__(self, width_ns):
        w = int(width_ns or 0)
        if w <= 0:
            raise ValueError("candle width must be > 0 ns")
        self.width_ns = w
        self._bars = {}   # symbol -> {bar_no, o, h, l, c, v, n}

    def add(self, tick):
        """Ingest one tick; return a closed candle dict if a bar finished.

        Returns None for every tick that does not close a bar. A tick that
        moves backwards in time (out-of-order tape) is still absorbed --
        OHLCV aggregation is commutative enough that this is safe for the
        checkpoint use case -- but is recorded in the bar's `ooo` counter.
        """
        sym = tick.get("symbol")
        if not sym:
            return None
        ts = int(tick.get("exchange_ts_ns") or tick.get("ingest_ts_ns") or 0)
        if ts <= 0:
            return None
        px = mid(tick)
        vol = float(tick.get("volume") or 0.0)
        bar_no = ts // self.width_ns
        bar = self._bars.get(sym)
        closed = None
        if bar is None:
            self._bars[sym] = {"bar_no": bar_no, "o": px, "h": px, "l": px,
                               "c": px, "v": vol, "n": 1, "ooo": 0,
                               "start_ns": bar_no * self.width_ns}
        elif bar_no < bar["bar_no"]:
            # Late tick: fold into the open bar's stats but count it so
            # operators can see a misbehaving tape.
            bar["h"] = max(bar["h"], px)
            bar["l"] = min(bar["l"], px)
            bar["v"] += vol
            bar["n"] += 1
            bar["ooo"] += 1
        elif bar_no > bar["bar_no"]:
            closed = self._close(sym)
            self._bars[sym] = {"bar_no": bar_no, "o": px, "h": px, "l": px,
                               "c": px, "v": vol, "n": 1, "ooo": 0,
                               "start_ns": bar_no * self.width_ns}
        else:
            bar["h"] = max(bar["h"], px)
            bar["l"] = min(bar["l"], px)
            bar["c"] = px
            bar["v"] += vol
            bar["n"] += 1
        return closed

    def _close(self, sym):
        b = self._bars[sym]
        return self._bar_dict(sym, b)

    @staticmethod
    def _bar_dict(sym, b):
        return {
            "symbol": sym,
            "ts": int(b["start_ns"] // 1_000_000_000),  # epoch seconds
            "open": b["o"], "high": b["h"], "low": b["l"],
            "close": b["c"], "volume": b["v"],
            "ticks": b["n"], "ooo_ticks": b["ooo"],
        }

    def current(self, symbol=None):
        """In-flight (unclosed) bars: {symbol: bar} or one bar."""
        if symbol:
            b = self._bars.get(str(symbol).upper())
            return self._bar_dict(str(symbol).upper(), b) if b else None
        return {s: self._bar_dict(s, b) for s, b in self._bars.items()}

    def flush(self):
        """Close every open bar now. Returns the list of closed candles."""
        closed = []
        for sym in list(self._bars):
            closed.append(self._close(sym))
        self._bars.clear()
        return closed
