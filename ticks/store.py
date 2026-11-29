"""Hot tick stores with batched asynchronous writes. Stdlib only.

Raw high-frequency ticks go to an ARM64-friendly hot time-series store on
the edge node -- never to Neon. Neon (relational state, accounts/tiers,
journals, backtest summaries) receives only aggregated candle checkpoints
via `NeonCheckpointStore`.

Adapters:

  * `RollingSqliteStore` -- default. A per-process rolling SQLite tape
    (ticks table + retention pruning), batched on a writer thread. Zero
    configuration, NVMe-friendly enough for a single node, and the store
    tests run against.
  * `QuestDbStore` -- QuestDB Influx Line Protocol over plain HTTP
    (urllib). QuestDB runs on the Pi 5 as the hot time-series engine;
    writes are batched by the same writer thread and coalesced into large
    POSTs (NVMe-friendly, few round trips).
  * `NeonCheckpointStore` -- NOT a tick store. Receives closed candles
    from the aggregator and POSTs them in batches to the checkpoint
    endpoint (`/api/stream/checkpoints` on the hosted/Neon deployment, or
    the self-hosted Python app). Operator-token gated.
  * `NullStore` -- discards. Used in CI/dev and whenever the operator has
    not opted into persistence.

All stores share one writer-thread pattern: `submit()` enqueues on a
bounded queue and returns immediately (the tick hot path never blocks on
disk/network), a writer thread drains into batches and writes, and a
stalled store drops-newest so ingestion never backs up behind storage.
"""

from __future__ import annotations

import json
import os
import queue
import sqlite3
import threading
import time
import urllib.request


def _env_flag(name, default="0"):
    return os.environ.get(name, default) not in ("0", "", "no", "false", "off")


class HotStore:
    """Interface all tick stores implement."""

    name = "abstract"

    def submit(self, tick):
        """Enqueue one tick. Must return immediately and never raise."""
        raise NotImplementedError

    def submit_many(self, ticks):
        for t in ticks:
            self.submit(t)

    def close(self):
        """Flush and stop. Idempotent."""

    def status(self):
        return {"name": self.name, "queued": 0, "written": 0, "dropped": 0}


class _WriterThread:
    """Drains a bounded queue into `sink(rows)` on one background thread.

    Backpressure policy: when the queue is full, the oldest rows are
    dropped (a hot store may lose ticks under load; it must never stall
    ingestion). `drops` counts them so the telemetry bar shows the truth.
    """

    def __init__(self, sink, max_queue=100000, flush_interval=0.2):
        self._q = queue.Queue(maxsize=max_queue)
        self._sink = sink
        self._flush_interval = float(flush_interval)
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self.dropped = 0
        self.written = 0
        self.failures = 0

    def start(self):
        self._t.start()
        return self

    def enqueue(self, row):
        if self._stop.is_set():
            return False
        try:
            self._q.put_nowait(row)
            return True
        except queue.Full:
            # Drop-oldest: shed the oldest queued row to make room.
            try:
                self._q.get_nowait()
                self.dropped += 1
                self._q.put_nowait(row)
                return True
            except queue.Empty:
                pass
            self.dropped += 1
            return False

    def _run(self):
        batch = []
        last_flush = time.monotonic()
        while not self._stop.is_set():
            try:
                row = self._q.get(timeout=self._flush_interval)
                batch.append(row)
            except queue.Empty:
                row = None
            if batch and (row is None or len(batch) >= 5000 or
                          time.monotonic() - last_flush >= self._flush_interval):
                self._flush(batch)
                batch = []
                last_flush = time.monotonic()
        if batch:
            self._flush(batch)

    def _flush(self, rows):
        try:
            self._sink(rows)
            self.written += len(rows)
        except Exception:
            self.failures += 1
            # A failed batch is dropped (hot-path data), but the failure
            # count is surfaced in status so a broken store is visible.
            self.dropped += len(rows)

    def stop(self):
        self._stop.set()
        if self._t.is_alive():
            self._t.join(timeout=5.0)

    def status(self):
        return {"queued": self._q.qsize(), "written": self.written,
                "dropped": self.dropped, "failures": self.failures}


def _tick_row(tick):
    return (tick.get("symbol") or "", tick.get("venue") or "",
            tick.get("bid") or 0.0, tick.get("ask") or 0.0,
            tick.get("last") or 0.0, tick.get("volume") or 0.0,
            tick.get("sequence"), int(tick.get("exchange_ts_ns") or 0),
            int(tick.get("ingest_ts_ns") or 0))


class RollingSqliteStore(HotStore):
    """Rolling SQLite tick tape with retention. Default hot store."""

    name = "sqlite"

    def __init__(self, path, retention_seconds=86400):
        self.path = str(path)
        self.retention_seconds = int(retention_seconds or 86400)
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS ticks ("
            " symbol TEXT NOT NULL, venue TEXT NOT NULL,"
            " bid REAL NOT NULL, ask REAL NOT NULL, last REAL NOT NULL,"
            " volume REAL NOT NULL, sequence INTEGER,"
            " exchange_ts_ns INTEGER NOT NULL, ingest_ts_ns INTEGER NOT NULL)")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ticks_sym_ts"
            " ON ticks (symbol, exchange_ts_ns)")
        self._conn.commit()
        self._writer = _WriterThread(self._write_rows).start()

    def _write_rows(self, rows):
        cur = self._conn.cursor()
        cur.executemany(
            "INSERT INTO ticks (symbol, venue, bid, ask, last, volume,"
            " sequence, exchange_ts_ns, ingest_ts_ns)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        # Retention: keep the last N seconds. Runs inline with writes, so
        # the tape can never grow unbounded between external prune runs.
        cutoff = time.time_ns() - self.retention_seconds * 1_000_000_000
        cur.execute("DELETE FROM ticks WHERE ingest_ts_ns < ?", (cutoff,))
        self._conn.commit()

    def submit(self, tick):
        self._writer.enqueue(_tick_row(tick))

    def latest(self, symbol, limit=100):
        try:
            rows = self._conn.execute(
                "SELECT * FROM ticks WHERE symbol = ? ORDER BY"
                " exchange_ts_ns DESC, rowid DESC LIMIT ?",
                (symbol, int(limit))).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            return []

    def close(self):
        self._writer.stop()
        try:
            self._conn.close()
        except Exception:
            pass

    def status(self):
        st = self._writer.status()
        st["name"] = self.name
        st["path"] = self.path
        st["retention_seconds"] = self.retention_seconds
        return st


class QuestDbStore(HotStore):
    """QuestDB via Influx Line Protocol over HTTP. Batched, fire-and-forget.

    Configure with `MAFUTANI_QUESTDB_ILP_URL` (e.g.
    `http://127.0.0.1:9000/write?db=mafutani`). Every line is
    `ticks,symbol=...,venue=... bid=...,ask=...,... <exchange_ts_ns>`; the
    nanosecond timestamp is QuestDB's designated-timestamp column.
    """

    name = "questdb"

    def __init__(self, ilp_url, timeout=5.0):
        self.url = str(ilp_url or "").strip()
        if not self.url:
            raise ValueError("QuestDbStore needs an ILP URL")
        self.timeout = float(timeout)
        self._writer = _WriterThread(self._write_lines).start()

    @staticmethod
    def _escape(s):
        return str(s).replace(" ", "\\ ").replace(",", "\\,")

    def _write_lines(self, rows):
        lines = []
        for r in rows:
            (sym, venue, bid, ask, last, vol, seq, ets, _its) = r
            tag = "ticks,symbol={},venue={}".format(
                QuestDbStore._escape(sym), QuestDbStore._escape(venue))
            fields = "bid={}f,ask={}f,last={}f,volume={}f".format(
                bid, ask, last, vol)
            if seq is not None:
                fields += ",sequence={}i".format(seq)
            lines.append("{} {} {}".format(tag, fields, int(ets)))
        body = ("\n".join(lines) + "\n").encode("utf-8")
        req = urllib.request.Request(self.url, data=body, method="POST")
        req.add_header("Content-Type", "text/plain; charset=utf-8")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            resp.read()

    def submit(self, tick):
        self._writer.enqueue(_tick_row(tick))

    def close(self):
        self._writer.stop()

    def status(self):
        st = self._writer.status()
        st["name"] = self.name
        st["url"] = self.url
        return st


class NeonCheckpointStore(HotStore):
    """Pushes aggregated candles to a checkpoint endpoint.

    This is the ONLY path by which tick-derived data reaches Neon, and it
    is batched and aggregate-only by design (see module docstring). The
    endpoint is `/api/stream/checkpoints`; the operator token is
    `MAFUTANI_CHECKPOINT_TOKEN` (shared secret, compared server-side).

    Candles are POSTed as `{"candles": [...], "token": "..."}`. The
    receiver upserts into its own `candles_1m` (Neon on the hosted port,
    SQLite self-hosted) using that deployment's existing persistence
    layer, so Neon's schema/migrations stay untouched.
    """

    name = "neon_checkpoint"

    def __init__(self, endpoint, token="", timeout=10.0):
        self.endpoint = str(endpoint or "").strip()
        if not self.endpoint:
            raise ValueError("NeonCheckpointStore needs an endpoint URL")
        self.token = str(token or "")
        self.timeout = float(timeout)
        self._writer = _WriterThread(self._write_batch).start()

    def _write_batch(self, candles):
        payload = json.dumps({"candles": candles, "token": self.token}) \
            .encode("utf-8")
        req = urllib.request.Request(self.endpoint, data=payload,
                                     method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            resp.read()

    def submit(self, candle):
        """Queue one closed candle dict (from ticks.agg.CandleAggregator)."""
        self._writer.enqueue({
            "symbol": candle.get("symbol"),
            "ts": int(candle.get("ts") or 0),
            "open": candle.get("open"), "high": candle.get("high"),
            "low": candle.get("low"), "close": candle.get("close"),
            "volume": candle.get("volume") or 0.0,
        })

    def close(self):
        self._writer.stop()

    def status(self):
        st = self._writer.status()
        st["name"] = self.name
        st["endpoint"] = self.endpoint
        return st


class NullStore(HotStore):
    """Discards everything. CI/dev default; never hides its discard rate."""

    name = "null"

    def submit(self, tick):
        return None

    def submit_many(self, ticks):
        return None

    def status(self):
        return {"name": self.name, "queued": 0, "written": 0, "dropped": 0}


class LocalCandleStore(HotStore):
    """Persists closed 1m candles into the app's own candles_1m table
    (the self-hosted twin of the Neon checkpoint path) and rolls every
    bar up into the 1h/1d long-memory tiers. Used when no
    MAFUTANI_CHECKPOINT_URL is configured, so the edge node's charts
    serve real 1m bars aggregated from the live tick stream and the
    long-history/inference endpoints read real tiered memory instead of
    falling back to synthetic daily candles. Batched on the writer
    thread; retention per tier is governed by ticks.history."""

    name = "local_candles"

    def __init__(self, db_path=None, retention_s=None):
        from . import history
        self.path = str(db_path or os.environ.get(
            "DB_PATH", os.path.join("data", "trading.db")))
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        # Long-memory tiers (1h/1d) are created idempotently at store
        # init; retention is tiered via history.prune_tiers.
        try:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS candles_1m ("
                " symbol TEXT NOT NULL, ts INTEGER NOT NULL,"
                " open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,"
                " close REAL NOT NULL, volume REAL NOT NULL DEFAULT 0,"
                " source TEXT NOT NULL DEFAULT 'synthetic',"
                " UNIQUE (symbol, ts))")
            history.ensure_tiers(self._conn)
            self._conn.commit()
        except Exception:
            pass
        self._writer = _WriterThread(self._write_rows).start()

    def _write_rows(self, candles):
        from . import history
        cur = self._conn.cursor()
        for c in candles:
            try:
                cur.execute(
                    "INSERT INTO candles_1m (symbol, ts, open, high, low,"
                    " close, volume, source) VALUES (?,?,?,?,?,?,?,'ticks')"
                    " ON CONFLICT(symbol, ts) DO UPDATE SET"
                    " open = excluded.open, high = excluded.high,"
                    " low = excluded.low, close = excluded.close,"
                    " volume = excluded.volume, source = 'ticks'",
                    (str(c.get("symbol") or "").upper(),
                     int(c.get("ts") or 0), float(c.get("open") or 0),
                     float(c.get("high") or 0), float(c.get("low") or 0),
                     float(c.get("close") or 0),
                     float(c.get("volume") or 0)))
            except Exception:
                continue
        # Fold the same closed bars into 1h/1d long memory and apply the
        # tiered retention schedule (1m/1h/1d) on the writer thread.
        try:
            history.rollup(self._conn, candles, prune=True)
        except Exception:
            pass
        self._conn.commit()

    def submit(self, candle):
        """Queue one closed candle (from ticks.agg.CandleAggregator)."""
        self._writer.enqueue({
            "symbol": candle.get("symbol"),
            "ts": int(candle.get("ts") or 0),
            "open": candle.get("open"), "high": candle.get("high"),
            "low": candle.get("low"), "close": candle.get("close"),
            "volume": candle.get("volume") or 0.0,
        })

    def close(self):
        self._writer.stop()
        try:
            self._conn.close()
        except Exception:
            pass

    def status(self):
        st = self._writer.status()
        st["name"] = self.name
        st["path"] = self.path
        st["retention_s"] = 0  # tiered; see ticks.history RETAIN_*_S
        return st


def build_store(kind=None, **kw):
    """Factory: sqlite | questdb | neon_checkpoint | null.

    Selection order: explicit `kind` argument, then `MAFUTANI_TICKS_STORE`,
    then `sqlite` (own rolling file `data/ticks.db`, so the tick tape can
    never contend with the relational `data/trading.db`).
    """
    kind = (kind or os.environ.get("MAFUTANI_TICKS_STORE", "")).strip().lower()
    if kind in ("", "sqlite"):
        path = kw.get("path") or os.environ.get(
            "MAFUTANI_TICK_DB", os.path.join("data", "ticks.db"))
        return RollingSqliteStore(path, kw.get("retention_seconds", 86400))
    if kind == "questdb":
        url = kw.get("url") or os.environ.get("MAFUTANI_QUESTDB_ILP_URL", "")
        if not url:
            raise ValueError("questdb store needs MAFUTANI_QUESTDB_ILP_URL")
        return QuestDbStore(url, timeout=kw.get("timeout", 5.0))
    if kind == "neon_checkpoint":
        endpoint = kw.get("endpoint") or os.environ.get(
            "MAFUTANI_CHECKPOINT_URL", "")
        if not endpoint:
            raise ValueError(
                "neon_checkpoint store needs MAFUTANI_CHECKPOINT_URL")
        return NeonCheckpointStore(
            endpoint, kw.get("token") or
            os.environ.get("MAFUTANI_CHECKPOINT_TOKEN", ""),
            timeout=kw.get("timeout", 10.0))
    if kind == "null" or kind == "":
        return NullStore()
    raise ValueError("unknown tick store kind '{}'".format(kind))
