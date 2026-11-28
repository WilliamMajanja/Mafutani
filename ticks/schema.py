"""Canonical tick event schema for Mafutani. Stdlib only.

One strongly-typed shape for every tick that enters or leaves the platform,
whether it comes from a live exchange WebSocket, a deterministic simulator,
or a tick-replay file. Normalizing at the boundary is what lets the fan-out
hub, hot stores, candle aggregator and execution engine all share one
vocabulary -- and what keeps a venue-specific quirk from leaking into any
consumer.

Canonical fields (all present on every valid tick):

    symbol          instrument name, e.g. "BTCUSD" (uppercased)
    venue           exchange/feed name, e.g. "kraken", "sim", "replay"
    bid             best bid, float > 0 when present
    ask             best ask, float > 0 when present
    last            last traded price, float > 0 when present
    volume          traded volume of this event, float >= 0
    sequence        venue sequence number (int) or None when the venue
                    does not provide one
    exchange_ts_ns  exchange-reported timestamp, nanoseconds since epoch
    ingest_ts_ns    local ingest timestamp, nanoseconds since epoch

`bid`/`ask`/`last` may be 0.0 only when the venue genuinely did not quote a
side for this event (e.g. a trade-only tick). A *book* tick is required to
have bid <= ask whenever both are present; `normalize` refuses a crossed
book rather than publishing a negative spread that would look like a real
quote (same discipline as data.feeds.fetch_venue_book).
"""

from __future__ import annotations

import time

#: Field order for serialization. Consumers must not rely on order, but a
#: fixed tuple makes the schema explicit in one place.
TICK_FIELDS = ("symbol", "venue", "bid", "ask", "last", "volume",
               "sequence", "exchange_ts_ns", "ingest_ts_ns")


class TickError(ValueError):
    """A tick failed normalization. The caller decides whether to drop it."""


def now_ns():
    """Wall-clock nanoseconds since epoch, for ingest timestamps."""
    return time.time_ns()


def _num(value, default=0.0, minimum=None, name="value"):
    """Coerce a venue price/size (often a string) to a float.

    None / "" / "0" / NaN / infinities must not become prices: a missing
    side is 0.0 (distinct from a present-but-zero side, which callers treat
    as "no quote"). Negative values are refused only when `minimum` is set,
    because a negative tick *sequence* is legal to reject but a negative
    price is a defect wherever it appears.
    """
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):  # NaN guard
        return default
    if minimum is not None and f < minimum:
        raise TickError("{} must be >= {}, got {}".format(name, minimum, f))
    return f


def normalize(tick, venue="", symbol="", now=None):
    """Return a dict with exactly TICK_FIELDS, or raise TickError.

    Accepts any mapping (venue payloads, simulator dicts, stored rows).
    Missing numeric fields become 0.0; missing sequence becomes None.
    `symbol` and `venue` default to the payload's own values so a source
    that already stamps them needs no duplication.
    """
    if not isinstance(tick, dict):
        raise TickError("tick must be a mapping, got {}".format(
            type(tick).__name__))
    sym = str(tick.get("symbol") or symbol or "").strip().upper()
    if not sym:
        raise TickError("tick has no symbol")
    ven = str(tick.get("venue") or venue or "").strip().lower()
    if not ven:
        raise TickError("tick {} has no venue".format(sym))
    bid = _num(tick.get("bid"), 0.0, 0.0, "bid")
    ask = _num(tick.get("ask"), 0.0, 0.0, "ask")
    last = _num(tick.get("last"), 0.0, 0.0, "last")
    vol = _num(tick.get("volume"), 0.0, 0.0, "volume")
    if bid > 0 and ask > 0 and ask < bid:
        raise TickError(
            "crossed book for {} (bid {} > ask {})".format(sym, bid, ask))
    seq = tick.get("sequence")
    if seq is not None:
        try:
            seq = int(seq)
        except (TypeError, ValueError):
            raise TickError("sequence must be an integer, got {!r}".format(seq))
    try:
        ets = int(tick.get("exchange_ts_ns") or 0)
    except (TypeError, ValueError):
        raise TickError("exchange_ts_ns must be an integer")
    its = int(tick.get("ingest_ts_ns") or (now or now_ns()))
    try:
        its = int(its)
    except (TypeError, ValueError):
        its = now_ns()
    return {
        "symbol": sym,
        "venue": ven,
        "bid": bid,
        "ask": ask,
        "last": last,
        "volume": vol,
        "sequence": seq,
        "exchange_ts_ns": ets,
        "ingest_ts_ns": its,
    }


def is_valid(tick):
    """True when normalize() would accept this payload."""
    try:
        normalize(tick)
        return True
    except TickError:
        return False


def mid(tick):
    """Mid price, or last, or 0.0. Never raises."""
    bid, ask, last = (tick or {}).get("bid", 0), (tick or {}).get("ask", 0), \
        (tick or {}).get("last", 0)
    if bid > 0 and ask > 0:
        return (bid + ask) / 2.0
    return float(last or 0.0)


def spread_bps(tick):
    """Spread in basis points of mid, or None when unpriced."""
    m = mid(tick)
    if m <= 0:
        return None
    b, a = (tick or {}).get("bid", 0), (tick or {}).get("ask", 0)
    if b <= 0 or a <= 0:
        return None
    return (a - b) / m * 10000.0


def to_dict(tick):
    """A dict restricted to TICK_FIELDS (drops venue extras)."""
    return {k: tick.get(k) for k in TICK_FIELDS}
