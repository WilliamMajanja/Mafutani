#!/usr/bin/env python3
"""Fetch Raspberry Pi Holdings plc (LSE: RPI.L) daily bars from free
sources. Stdlib only.

The Raspberry Pi IPO (June 2024) listed on the London Stock Exchange as
RPI.L. Free, no-key sources for LSE data:

  * Stooq  -- https://stooq.com/q/d/l/?s=rpi.uk&i=d  (CSV)
  * Yahoo  -- chart API (used by the legacy fetch scripts; Yahoo can
             throttle/change endpoints without notice)

Precedence: stooq, then yahoo. Both are DELAYED end-of-day data, which
this script stores as daily reference candles with `source='stooq'` /
`'yahoo-chart'` -- exactly the provenance the rest of the app expects.
Nothing here is a live price feed.

OpenInsider (insider-transaction filings) publishes no official API and
its terms do not allow scraping; operators who want insider-filing data
should obtain it through licensed data channels and treat it as
research input, never as a price feed. This script does not touch it.
"""

import csv
import io
import json
import os
import sys
import urllib.request

SYMBOL = "RPI"          # app-side symbol for Raspberry Pi Holdings
STOOQ_SYMBOL = "rpi.uk"
YAHOO_SYMBOL = "RPI.L"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "mafutani/1.1"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read().decode("utf-8", "replace")


def stooq_daily():
    """[(ts, open, high, low, close, volume)] from stooq, or []."""
    text = _get("https://stooq.com/q/d/l/?s={}&i=d".format(STOOQ_SYMBOL))
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        try:
            ts = int(__import__("time").mktime(
                __import__("time").strptime(r["Date"], "%Y-%m-%d")))
            rows.append((ts, float(r["Open"]), float(r["High"]),
                         float(r["Low"]), float(r["Close"]),
                         float(r.get("Volume") or 0)))
        except Exception:
            continue
    return rows


def yahoo_daily():
    """[(ts, o, h, l, c, v)] from Yahoo's chart API, or []."""
    import time
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/{}"
           "?range=2y&interval=1d".format(YAHOO_SYMBOL))
    data = json.loads(_get(url))
    result = (data.get("chart") or {}).get("result") or []
    if not result:
        return []
    r = result[0]
    ts = r.get("timestamp") or []
    q = (r.get("indicators", {}).get("quote") or [{}])[0]
    rows = []
    for i, t in enumerate(ts):
        try:
            rows.append((int(t), float(q["open"][i]), float(q["high"][i]),
                         float(q["low"][i]), float(q["close"][i]),
                         float(q["volume"][i] or 0)))
        except Exception:
            continue
    return rows


def main():
    rows = stooq_daily()
    source = "stooq"
    if not rows:
        rows = yahoo_daily()
        source = "yahoo-chart"
    if not rows:
        print("no data from either free source", file=sys.stderr)
        sys.exit(1)
    # Upsert into candles_1d (the app's daily table) with provenance.
    from data.db import connect
    conn = connect()
    written = 0
    for ts, o, h, l, c, v in rows:
        conn.execute(
            "INSERT INTO candles_1d (symbol, ts, open, high, low, close,"
            " volume, source) VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT(symbol, ts) DO UPDATE SET"
            " open = excluded.open, high = excluded.high,"
            " low = excluded.low, close = excluded.close,"
            " volume = excluded.volume, source = excluded.source",
            (SYMBOL, ts, o, h, l, c, v, source))
        written += 1
    conn.execute(
        "INSERT OR IGNORE INTO symbols (symbol, asset_type, name, enabled,"
        " tick_size, lot_size) VALUES (?, 'equity',"
        " 'Raspberry Pi Holdings plc (LSE)', 1, 0.01, 1)", (SYMBOL,))
    conn.commit()
    print("upserted {} daily bars for {} from {}".format(
        written, SYMBOL, source))
    print("note: delayed end-of-day reference data, not a live feed; "
          "provenance column keeps it out of any evidence gate.")


if __name__ == "__main__":
    main()
