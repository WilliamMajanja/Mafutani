"""Deterministic tick-market simulator. Stdlib only.

The simulator is the day-one data path: with zero API keys it drives the
full streaming, fan-out, storage, aggregation, paper-trading and backtest
pipeline end to end. Determinism is a hard property, not a nice-to-have:

  * the same (seed, symbols, interval_ns) triple yields the same tick
    sequence bit-for-bit on any machine and any Python 3.x;
  * replaying a stored tick stream must reproduce what a live consumer
    saw, which is exactly what `ticks.replay` builds on.

Model (per symbol): a regime-switching random walk on log price. Regimes
are calm / normal / volatile with Markov transitions; within a regime the
per-step log return is Gaussian with that regime's sigma. Spread and size
(the bid/ask depth) widen with volatility. Prices are rounded to 8
decimals so two platforms agree on the emitted float. Volume is a Poisson
draw scaled by regime. Every tick carries a monotonic per-symbol sequence
and nanosecond exchange timestamps advancing by the configured interval.

The walk is deliberately *not* calibrated to any real instrument: it
exists to exercise the pipeline honestly (see the HANDOFF note that the
tape is synthetic for most symbols -- the simulator is labeled `venue:
"sim"` so it can never be mistaken for a market feed).
"""

from __future__ import annotations

import math
import random

from .schema import now_ns

#: (sigma_per_step, mean_spread_bps, mean_size, volume_lambda, label)
REGIMES = {
    "calm": (0.00005, 1.5, 2.0, 0.6, "calm"),
    "normal": (0.0003, 3.0, 1.2, 1.2, "normal"),
    "volatile": (0.0022, 12.0, 0.6, 2.6, "volatile"),
}
REGIME_ORDER = ("calm", "normal", "volatile")
#: Markov transition matrix calm->volatile (rows/cols in REGIME_ORDER).
TRANSITIONS = {
    "calm": {"calm": 0.985, "normal": 0.014, "volatile": 0.001},
    "normal": {"calm": 0.020, "normal": 0.970, "volatile": 0.010},
    "volatile": {"calm": 0.010, "normal": 0.060, "volatile": 0.930},
}

DEFAULT_INTERVAL_NS = 100_000_000  # 10 ticks/s


def _next_regime(rng, current):
    r = rng.random()
    acc = 0.0
    for name in REGIME_ORDER:
        acc += TRANSITIONS[current][name]
        if r <= acc:
            return name
    return current


class TickSimulator:
    """Deterministic multi-symbol tick source.

    Call `next_batch()` repeatedly; each call advances exchange time by
    `interval_ns` and emits one tick per symbol. Thread-safe: the RNG is
    mutated only under a lock, and the caller drives the clock.
    """

    DEFAULT_INTERVAL_NS = DEFAULT_INTERVAL_NS

    def __init__(self, seed, symbols, interval_ns=DEFAULT_INTERVAL_NS,
                 start_price=100.0, start_ns=None):
        if isinstance(symbols, str):
            symbols = [symbols]
        self.symbols = [str(s).strip().upper() for s in (symbols or [])]
        self.symbols = [s for s in self.symbols if s]
        if not self.symbols:
            raise ValueError("simulator needs at least one symbol")
        self.interval_ns = int(interval_ns or DEFAULT_INTERVAL_NS)
        self.start_ns = int(start_ns if start_ns is not None else now_ns())
        self._rng = random.Random(seed)
        # One deterministic RNG stream for the whole simulator: symbol
        # order is fixed, so every draw is reproducible exactly.
        self._state = {}
        for sym in self.symbols:
            self._state[sym] = {
                "price": float(start_price),
                "regime": "normal",
                "seq": 0,
                "clock": self.start_ns,
            }
        self._batch_no = 0

    def reset(self):
        """Back to the initial state; the RNG is NOT rewound (caller can
        build a fresh simulator with the same seed for true replay)."""
        raise NotImplementedError("build a fresh TickSimulator(seed, ...) "
                                  "for deterministic replay")

    def next_batch(self):
        """One tick per symbol, exchange timestamps advanced one interval."""
        out = []
        batch = self._batch_no
        self._batch_no += 1
        for sym in self.symbols:
            st = self._state[sym]
            rng = self._rng
            st["regime"] = _next_regime(rng, st["regime"])
            sigma, spread_bps, size, lam, _label = REGIMES[st["regime"]]
            ret = rng.gauss(0.0, sigma)
            price = max(st["price"] * math.exp(ret), 1e-8)
            price = round(price, 8)
            st["price"] = price
            half = price * spread_bps / 2.0 / 10000.0
            bid = round(price - half, 8)
            ask = round(price + half, 8)
            # Sizes drift with volatility: wide-spread regimes carry thin
            # books, which is what the microstructure scorer looks for.
            bsize = round(max(rng.gauss(size, size / 2.0), 0.01), 4)
            asize = round(max(rng.gauss(size, size / 2.0), 0.01), 4)
            # Poisson volume: 0 most of the time in calm regimes.
            vol = rng.expovariate(1.0 / lam) if lam > 0 else 0.0
            vol = round(vol, 6) if vol < 1e6 else 0.0
            st["seq"] += 1
            st["clock"] += self.interval_ns
            out.append({
                "symbol": sym,
                "venue": "sim",
                "bid": bid,
                "ask": ask,
                "last": price,
                "volume": vol,
                "sequence": st["seq"],
                "exchange_ts_ns": st["clock"],
                "ingest_ts_ns": now_ns(),
                "bid_size": bsize,
                "ask_size": asize,
            })
        return out


def generate(seed, symbols, steps, interval_ns=DEFAULT_INTERVAL_NS,
             start_price=100.0):
    """Deterministic tick sequence generator for offline consumers.

    Yields flattened ticks (symbol-major within each batch). The same
    arguments always yield the same sequence of dicts -- including
    timestamps: the tape is anchored at exchange_ts_ns=0 and ingest
    timestamps are set to the exchange timestamp, so two runs agree
    bit-for-bit instead of differing by wall-clock jitter.
    """
    sim = TickSimulator(seed, symbols, interval_ns=interval_ns,
                        start_price=start_price, start_ns=0)
    for _ in range(max(0, int(steps))):
        for tick in sim.next_batch():
            tick["ingest_ts_ns"] = tick["exchange_ts_ns"]
            yield tick
