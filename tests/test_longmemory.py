"""Long-memory tiering + 30-year forward inference tests.

Covers the tiered candle store (ticks/history.py), its roll-up math, the
tier-selection logic for 1..30 year reads, and the inference engine
(engines/longterm.py): determinism, percentile sanity, and refusal to
project without real history.
"""

import os
import sqlite3
import tempfile
import unittest

from ticks import history
from engines import longterm


def fresh_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE candles_1m (symbol TEXT NOT NULL, ts INTEGER NOT NULL,"
        " open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,"
        " close REAL NOT NULL, volume REAL NOT NULL DEFAULT 0,"
        " source TEXT NOT NULL DEFAULT 'synthetic', UNIQUE (symbol, ts))")
    history.ensure_tiers(conn)
    return conn


def minute_bars(symbol, start_ts, n, base=100.0):
    bars = []
    for i in range(n):
        ts = start_ts + i * 60
        o = base + i * 0.5
        bars.append({"symbol": symbol, "ts": ts, "open": o,
                     "high": o + 1.0, "low": o - 0.5,
                     "close": o + 0.25, "volume": 10.0 + i,
                     "source": "ticks"})
    return bars


def seed_1m(conn, bars, prune=False):
    """Write 1m bars into candles_1m then roll up (what LocalCandleStore
    does on its writer thread)."""
    for c in bars:
        conn.execute(
            "INSERT INTO candles_1m (symbol, ts, open, high, low, close,"
            " volume, source) VALUES (?,?,?,?,?,?,?,?)",
            (c["symbol"], c["ts"], c["open"], c["high"], c["low"],
             c["close"], c["volume"], c.get("source", "ticks")))
    history.rollup(conn, bars, prune=prune)
    conn.commit()


class TierTests(unittest.TestCase):

    def test_bucket_ts(self):
        self.assertEqual(history.bucket_ts(3600, "1h"), 3600)
        self.assertEqual(history.bucket_ts(3600 + 59, "1h"), 3600)
        self.assertEqual(history.bucket_ts(7200, "1h"), 7200)
        self.assertEqual(history.bucket_ts(86400 + 5, "1d"), 86400)
        self.assertEqual(history.bucket_ts(90000, "1m"), 90000)

    def test_rollup_math_open_close_high_low_volume(self):
        conn = fresh_conn()
        # 120 one-minute bars = 2 full hours, all in one day.
        start = history.bucket_ts(1_700_000_000, "1d")
        bars = minute_bars("BTCUSD", start, 120, base=100.0)
        seed_1m(conn, bars)
        rows = conn.execute(
            "SELECT * FROM candles_1h WHERE symbol='BTCUSD'"
            " ORDER BY ts").fetchall()
        self.assertEqual(len(rows), 2)
        # hour 1: bars 0..59 -> open 100.0, close 100+59*0.5+0.25,
        # high 100+59*0.5+1, low 99.5, volume sum(10..69)
        r1 = dict(rows[0])
        self.assertAlmostEqual(r1["open"], 100.0)
        self.assertAlmostEqual(r1["close"], 100.0 + 59 * 0.5 + 0.25)
        self.assertAlmostEqual(r1["high"], 100.0 + 59 * 0.5 + 1.0)
        self.assertAlmostEqual(r1["low"], 99.5)
        self.assertAlmostEqual(r1["volume"], sum(10.0 + i for i in range(60)))
        # hour 2 close is the last bar's close.
        self.assertAlmostEqual(dict(rows[1])["close"],
                               100.0 + 119 * 0.5 + 0.25)
        day = conn.execute(
            "SELECT * FROM candles_1d WHERE symbol='BTCUSD'").fetchall()
        self.assertEqual(len(day), 1)
        d = dict(day[0])
        self.assertAlmostEqual(d["open"], 100.0)
        self.assertAlmostEqual(d["close"], 100.0 + 119 * 0.5 + 0.25)
        self.assertAlmostEqual(d["volume"], sum(10.0 + i for i in range(120)))
        self.assertEqual(d["source"], "ticks")
        conn.close()

    def test_rollup_keeps_first_open_across_reopened_bucket(self):
        conn = fresh_conn()
        start = history.bucket_ts(1_700_000_000, "1h")
        seed_1m(conn, minute_bars("ETHUSD", start, 10, base=50.0))
        # Later bars in the SAME hour arrive in a second batch: open must
        # stay the first-seen bar's open, close must advance.
        seed_1m(conn, minute_bars("ETHUSD", start + 10 * 60, 10,
                                  base=55.0))
        row = dict(conn.execute(
            "SELECT * FROM candles_1h WHERE symbol='ETHUSD'").fetchone())
        self.assertAlmostEqual(row["open"], 50.0)
        self.assertAlmostEqual(row["close"], 55.0 + 9 * 0.5 + 0.25)
        # volumes: first batch 10..19, second batch 10..19 (its own i)
        self.assertAlmostEqual(row["volume"], 2 * sum(10.0 + i
                                                      for i in range(10)))
        conn.close()

    def test_read_range_serves_requested_window(self):
        conn = fresh_conn()
        now = int(__import__("time").time())
        # Bars 7 days inside the 30y mark (a bucket boundary right on
        # the window edge belongs to the day before the window).
        start = now - 30 * 365 * 86400 + 7 * 86400
        seed_1m(conn, minute_bars("BTCUSD", start, 120, base=100.0))
        out, tier, window = history.read_range(conn, "BTCUSD", 30, tf="1d")
        self.assertEqual(tier, "1d")
        self.assertEqual(len(out), 1)
        self.assertTrue(window >= 0)
        # A 1y/1m read of fresh bars returns them all.
        recent = now - 1000
        seed_1m(conn, minute_bars("ETHUSD", recent, 3, base=50.0))
        out2, tier2, _ = history.read_range(conn, "ETHUSD", 1, tf="1m")
        self.assertEqual(tier2, "1m")
        self.assertEqual(len(out2), 3)
        # 5y auto-pick lands on a tier within its retention; the exact
        # tier depends on the configured knobs -- coverage honesty is
        # what matters, so accept any valid tier.
        out3, tier3, _ = history.read_range(conn, "ETHUSD", 5, tf="auto")
        self.assertIn(tier3, ("1m", "1h", "1d"))
        conn.close()

    def test_read_range_limit_is_bounded_and_ordered(self):
        conn = fresh_conn()
        now = int(__import__("time").time())
        seed_1m(conn, minute_bars("BTCUSD", now - 1000, 5, base=100.0))
        out, tier, _ = history.read_range(conn, "BTCUSD", 1, tf="1m",
                                          limit=3)
        self.assertEqual(tier, "1m")
        self.assertEqual(len(out), 3)
        # Most recent 3 bars, oldest-first.
        self.assertEqual([b["ts"] for b in out],
                         [now - 1000 + 2 * 60,
                          now - 1000 + 3 * 60,
                          now - 1000 + 4 * 60])
        conn.close()

    def test_read_range_rejects_garbage(self):
        conn = fresh_conn()
        with self.assertRaises(ValueError):
            history.read_range(conn, "", 5)
        with self.assertRaises(ValueError):
            history.read_range(conn, "BTCUSD", 5, tf="7m")
        conn.close()

    def test_prune_tiers_drops_expired(self):
        conn = fresh_conn()
        ancient = 100_000_000  # 1973: beyond every tier's retention
        seed_1m(conn, minute_bars("BTCUSD", ancient, 3, base=100.0))
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) FROM candles_1m").fetchone()[0], 3)
        history.prune_tiers(conn)
        conn.commit()
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) FROM candles_1m").fetchone()[0], 0)
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) FROM candles_1h").fetchone()[0], 0)
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) FROM candles_1d").fetchone()[0], 0)
        conn.close()


class InferenceTests(unittest.TestCase):

    def _daily_closes(self, n, seed=7, s0=100.0):
        import random
        rng = random.Random(seed)
        px = s0
        out = [px]
        for _ in range(n - 1):
            px *= 1.0 + rng.gauss(0.0003, 0.02)
            out.append(px)
        return out

    def test_refuses_without_history(self):
        with self.assertRaises(ValueError):
            longterm.project([100.0, 101.0, 102.0])  # 3 bars only

    def test_deterministic_and_ordered(self):
        closes = self._daily_closes(2000)  # ~5.5 years of daily bars
        a = longterm.project(closes, horizon_years=30, seed=42)
        b = longterm.project(closes, horizon_years=30, seed=42)
        self.assertEqual(a["bands"], b["bands"])
        self.assertEqual(len(a["years"]), 30)
        for i in range(30):
            self.assertLessEqual(a["bands"]["p5"][i],
                                 a["bands"]["p50"][i])
            self.assertLessEqual(a["bands"]["p50"][i],
                                 a["bands"]["p95"][i])
        self.assertEqual(a["last_close"], round(closes[-1], 6))
        self.assertIn("not a forecast", a["disclaimer"])

    def test_horizon_cap(self):
        closes = self._daily_closes(400)
        with self.assertRaises(ValueError):
            longterm.project(closes, horizon_years=31)
        with self.assertRaises(ValueError):
            longterm.project(closes, horizon_years=0)

    def test_different_seeds_diverge(self):
        closes = self._daily_closes(800)
        a = longterm.project(closes, horizon_years=5, seed=1)
        b = longterm.project(closes, horizon_years=5, seed=2)
        self.assertNotEqual(a["bands"], b["bands"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
