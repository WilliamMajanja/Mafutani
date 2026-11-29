"""Long-memory tiering for the tick-by-tick stream.

The mandate: every node of the application can read market data from
1, 5, 10, 15, 20, 25 and 30 years ago, and use that long memory as the
basis for 30-year forward inference.

Tick-by-tick data is kept hot only (the in-process ring plus recent 1m
bars). The durable long memory is a *tiered candle store* written from
the same closed 1m bars the tick engine already produces:

    1m  -> rolled up to 1h   (MAFUTANI_HISTORY_1M_YEARS, default 2)
    1m  -> rolled up to 1d   (MAFUTANI_HISTORY_1H_YEARS, default 10)
    1d  -> retained long     (MAFUTANI_HISTORY_1D_YEARS, default 40)

so a 30-year read is served from the 1d tier and a 5-year read from the
1h tier when it exists. Reads are single-table range scans on
(symbol, ts); no join, no recomputation at request time.

Roll-up correctness rule: the writer thread receives closed 1m bars in
timestamp order, so for each bucket the FIRST bar seen carries the
bucket's open and the LAST one its close. high/low/volume aggregate
monotonically. Backfill scripts ingest in ascending order for the same
reason.

Everything here is stdlib-only. Nothing is simulated or synthesized:
tiers contain exactly the bars the live feed produced (plus whatever
the operator deliberately backfills from a real source).
"""

import os
import sqlite3
import time

# Retention knobs, in seconds, read once at import time (systemd units
# restart cleanly; a live env change needs a restart, which is the same
# contract as every other MAFUTANI_* knob in this codebase).
def _years_to_s(years, default):
    try:
        return int(float(years) * 365 * 86400)
    except (TypeError, ValueError):
        return int(default * 365 * 86400)


RETAIN_1M_S = _years_to_s(os.environ.get("MAFUTANI_HISTORY_1M_YEARS"), 2)
RETAIN_1H_S = _years_to_s(os.environ.get("MAFUTANI_HISTORY_1H_YEARS"), 10)
RETAIN_1D_S = _years_to_s(os.environ.get("MAFUTANI_HISTORY_1D_YEARS"), 40)

TIER_TABLE = {"1m": "candles_1m", "1h": "candles_1h", "1d": "candles_1d"}
# Readable label for every horizon the app advertises.
HORIZONS = (1, 5, 10, 15, 20, 25, 30)

_CANDLE_DDL = (
    "CREATE TABLE IF NOT EXISTS {t} ("
    " symbol TEXT NOT NULL,"
    " ts INTEGER NOT NULL,"
    " open REAL NOT NULL,"
    " high REAL NOT NULL,"
    " low REAL NOT NULL,"
    " close REAL NOT NULL,"
    " volume REAL NOT NULL DEFAULT 0,"
    " source TEXT NOT NULL DEFAULT 'synthetic',"
    " UNIQUE (symbol, ts))")


def ensure_tiers(conn):
    """Create the 1h/1d tier tables (idempotent, boot-time call)."""
    for tbl in ("candles_1h", "candles_1d"):
        conn.execute(_CANDLE_DDL.format(t=tbl))
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_{t}_sym_ts ON {t}(symbol, ts)"
            .format(t=tbl))
    conn.commit()


def bucket_ts(ts, tf):
    """Bucket start for a candle timestamp at the given tier."""
    ts = int(ts)
    if tf == "1h":
        return ts - ts % 3600
    if tf == "1d":
        return ts - ts % 86400
    return ts


def rollup(conn, candles, prune=True):
    """Fold closed 1m bars into the 1h and 1d tiers.

    `candles` are rows as produced by the tick aggregator, assumed to
    arrive in timestamp order (see module docstring for the open/close
    rule). Also prunes expired bars from every tier; pruning runs here
    (on the writer thread, batched) rather than at read time.
    """
    for c in candles:
        sym = str(c.get("symbol") or "").upper()
        ts = int(c.get("ts") or 0)
        if not sym or not ts:
            continue
        try:
            o, h, l, cl = (float(c.get("open") or 0),
                           float(c.get("high") or 0),
                           float(c.get("low") or 0),
                           float(c.get("close") or 0))
            v = float(c.get("volume") or 0)
        except (TypeError, ValueError):
            continue
        src = str(c.get("source") or "ticks")
        for tf, table in (("1h", "candles_1h"), ("1d", "candles_1d")):
            bts = bucket_ts(ts, tf)
            conn.execute(
                "INSERT INTO {t} (symbol, ts, open, high, low, close,"
                " volume, source) VALUES (?,?,?,?,?,?,?,?)"
                " ON CONFLICT(symbol, ts) DO UPDATE SET"
                " high = MAX({t}.high, excluded.high),"
                " low = MIN({t}.low, excluded.low),"
                " close = excluded.close,"
                " volume = {t}.volume + excluded.volume".format(t=table),
                (sym, bts, o, h, l, cl, v, src))
    if prune:
        prune_tiers(conn)


def prune_tiers(conn):
    """Drop bars older than each tier's retention window."""
    now = int(time.time())
    for tf, table in (("1m", "candles_1m"),
                      ("1h", "candles_1h"),
                      ("1d", "candles_1d")):
        retain = {"1m": RETAIN_1M_S, "1h": RETAIN_1H_S,
                  "1d": RETAIN_1D_S}[tf]
        try:
            conn.execute("DELETE FROM {t} WHERE ts < ?"
                         .format(t=table), (now - retain,))
        except Exception:
            continue


def tier_for_years(years):
    """The coarsest tier that can still cover `years` of history."""
    years = float(years)
    if years <= RETAIN_1M_S / (365 * 86400):
        return "1m"
    if years <= RETAIN_1H_S / (365 * 86400):
        return "1h"
    return "1d"


def read_range(conn, symbol, years, tf="auto", limit=None):
    """Bars covering the last `years` years for `symbol`.

    tf in {"auto", "1m", "1h", "1d"}; "auto" picks the coarsest tier
    that still covers the requested horizon (a 30y read is served from
    1d, a 1y read from 1m or 1h as available). Returns
    (bars, tier_used, window) where bars are dicts with ts/open/high/
    low/close/volume/source and window is the span actually covered by
    data in seconds.
    """
    symbol = str(symbol or "").upper()
    if not symbol:
        raise ValueError("symbol required")
    years = float(years)
    if years < 0:
        raise ValueError("years must be >= 0")
    if tf == "auto":
        tf = tier_for_years(years)
    table = TIER_TABLE.get(tf)
    if table is None:
        raise ValueError("unknown tf %r" % (tf,))
    start = int(time.time()) - int(years * 365 * 86400)
    try:
        if limit and int(limit) > 0:
            # Bounded read: take the most recent N bars of the window in
            # SQL, never load a full multi-year range into memory and
            # tail-slice it in Python.
            rows = conn.execute(
                "SELECT ts, open, high, low, close, volume, source"
                " FROM {t} WHERE symbol = ? AND ts >= ?"
                " ORDER BY ts DESC LIMIT ?".format(t=table),
                (symbol, start, int(limit))).fetchall()
            rows = list(reversed(rows))
        else:
            rows = conn.execute(
                "SELECT ts, open, high, low, close, volume, source"
                " FROM {t} WHERE symbol = ? AND ts >= ? ORDER BY ts ASC"
                .format(t=table), (symbol, start)).fetchall()
    except Exception:
        return [], tf, 0
    bars = [{"ts": int(r["ts"]), "open": float(r["open"]),
             "high": float(r["high"]), "low": float(r["low"]),
             "close": float(r["close"]), "volume": float(r["volume"] or 0),
             "source": str(r["source"] or "")}
            for r in rows if isinstance(r, sqlite3.Row) or isinstance(r, dict)]
    window = (int(bars[-1]["ts"]) - int(bars[0]["ts"])) if bars else 0
    return bars, tf, window
