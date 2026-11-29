"""Long-horizon inference: 30-year projections from 30 years of memory.

This is the inference half of the long-memory mandate. Given a symbol's
daily history (up to 30 years back), it produces a forward distribution
over the next 30 years. It is *inference*, not prediction:

* Method: block bootstrap of historical daily log-returns (blocks of a
  trading month, so serial correlation survives), drift-preserving, with
  GARCH-lite volatility clustering (exponential weighting, lambda 0.94,
  RiskMetrics-style) so clustered-volatility regimes are preserved.
* Output: yearly percentile paths (p5/p25/p50/p75/p95) and the full
  scenario envelope, plus summary stats. Everything is deterministic for
  a given seed.
* Honesty: the result object always carries a disclaimer and the size of
  the historical window actually used. A projection over data the node
  does not have is refused (insufficient history error), never padded
  with simulated prices.

stdlib only: random + math. No network, no models to download, no
external dependencies. Every node can run this locally against its own
long-memory store.
"""

import math
import random


TRADING_DAYS = 365  # calendar-daily bars (1d tier is calendar-day bucketed)
DEFAULT_SEED = 20261129
MIN_DAILY_BARS = 252  # one year of daily data minimum for any projection
BLOCK_DAYS = 21       # ~one trading month per bootstrap block
LAMBDA_VOL = 0.94     # exponential decay for volatility clustering
DISCLAIMER = (
    "Inference, not prediction: a statistical projection of historical "
    "regimes. It is not a forecast, price target, investment advice, or "
    "a guarantee of any future value. Total loss possible."
)


def _log_returns(closes):
    rets = []
    prev = None
    for c in closes:
        if c is None or not math.isfinite(c) or c <= 0:
            continue
        if prev is not None and prev > 0:
            rets.append(math.log(c / prev))
        prev = c
    return rets


def _block_bootstrap(rets, days, rng):
    """Sample `days` returns from `rets` via block bootstrap."""
    n = len(rets)
    if n == 0:
        return []
    out = []
    while len(out) < days:
        if n <= BLOCK_DAYS:
            out.extend(rets)
        else:
            start = rng.randrange(n)
            blk = []
            for i in range(BLOCK_DAYS):
                blk.append(rets[(start + i) % n])
            out.extend(blk)
    return out[:days]


def _apply_vol_clustering(sampled, hist_var):
    """GARCH-lite: scale each sampled return by the evolving vol regime."""
    if hist_var <= 0:
        return sampled
    out = []
    h = hist_var
    for r in sampled:
        out.append(r * math.sqrt(h / hist_var))
        h = LAMBDA_VOL * h + (1.0 - LAMBDA_VOL) * r * r
    return out


def project(daily_closes, horizon_years=30, seed=DEFAULT_SEED,
            scenarios=600):
    """Project `horizon_years` forward from `daily_closes`.

    Returns a dict with yearly percentile paths, the historical window
    used, scenario count, method metadata and the disclaimer. Raises
    ValueError when there is not enough history (never fabricates it).
    """
    horizon_years = 30 if horizon_years is None else int(horizon_years)
    if horizon_years < 1 or horizon_years > 30:
        raise ValueError("horizon_years must be 1..30")
    closes = [float(c) for c in (daily_closes or [])]
    closes = [c for c in closes if math.isfinite(c) and c > 0]
    if len(closes) < MIN_DAILY_BARS:
        raise ValueError(
            "insufficient history for long-horizon inference: {} daily "
            "bars, need {}".format(len(closes), MIN_DAILY_BARS))
    rets = _log_returns(closes)
    n = len(rets)
    hist_var = sum(r * r for r in rets) / n if n else 0.0
    mu = sum(rets) / n if n else 0.0
    # Remove the historical drift from sampled blocks, then re-inject the
    # same drift: bootstrap should preserve the level, not double-count
    # the mean of the particular sample.
    centered = [r - mu for r in rets]

    rng = random.Random(seed)
    s0 = closes[-1]
    horizon_days = horizon_years * TRADING_DAYS
    yearly = horizon_days // TRADING_DAYS

    paths = []
    for _ in range(scenarios):
        sampled = _block_bootstrap(centered, horizon_days, rng)
        sampled = _apply_vol_clustering(sampled, hist_var)
        px = s0
        path = [px]
        for r in sampled:
            px = px * math.exp(r + mu)
            path.append(px)
        # yearly snapshots (end of each year)
        snaps = [path[i * TRADING_DAYS]
                 for i in range(1, yearly + 1)]
        paths.append(snaps)

    def pct(ys, p):
        ys = sorted(ys)
        k = int(round((p / 100.0) * (len(ys) - 1)))
        return ys[k]

    years = list(range(1, yearly + 1))
    bands = {}
    for p in (5, 25, 50, 75, 95):
        bands["p{}".format(p)] = [round(pct([pt[i] for pt in paths], p), 6)
                                  for i in range(yearly)]
    ann_vol = math.sqrt(hist_var * TRADING_DAYS) if hist_var else 0.0
    return {
        "symbol_tier": "1d",
        "history_bars": len(closes),
        "history_years": round(len(closes) / TRADING_DAYS, 2),
        "last_close": round(s0, 6),
        "horizon_years": horizon_years,
        "scenarios": scenarios,
        "seed": seed,
        "method": (
            "block-bootstrap ({blk}d blocks, drift-preserving) with "
            "GARCH-lite volatility clustering (lambda {lam})"
            .format(blk=BLOCK_DAYS, lam=LAMBDA_VOL)),
        "annualized_vol_hist": round(ann_vol, 6),
        "years": years,
        "bands": bands,
        "terminal": {k: v[-1] for k, v in bands.items()},
        "disclaimer": DISCLAIMER,
    }
