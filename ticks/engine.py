"""Tick engine: source -> hub -> stores/aggregator/scorers. Stdlib only.

The engine is the process-local orchestrator of the deterministic tick
pipeline. One thread pumps the source into the hub; every consumer
(stores, candle aggregation, microstructure scoring, gateway subscribers)
hangs off the hub so no consumer can block the pump. Storage writes never
run on the pump thread: the stores' writer threads own persistence.

Modes (reported by `status()` to the telemetry bar):
  LIVE      a live source (websocket / http poll) is configured
  REPLAY    a tape is being replayed (offline, deterministic)
  SIM       the deterministic simulator is driving (dev/CI, zero keys)
  OFFLINE   the engine is stopped or never started

Determinism: SIM and REPLAY are reproducible from their (seed/tape); LIVE
is not, and never claims to be.
"""

from __future__ import annotations

import os
import threading
import time

from .agg import CandleAggregator
from .hub import TickHub
from .signals import MicrostructureScorer
from .sources import build_source

CANDLE_WIDTH_NS = 60 * 1_000_000_000  # 1m candles


class TickEngine:
    """Wires a source, a hub, stores and aggregation into one loop."""

    def __init__(self, source, hub=None, tick_store=None,
                 checkpoint_store=None, candle_width_ns=CANDLE_WIDTH_NS,
                 signals=True):
        self.source = source
        self.hub = hub or TickHub()
        self.tick_store = tick_store
        self.checkpoint_store = checkpoint_store
        self.agg = CandleAggregator(candle_width_ns)
        self.scorer = MicrostructureScorer() if signals else None
        self._stop = threading.Event()
        self._thread = None
        self._pump_sub = self.hub.subscribe("__engine__", capacity=65536)
        self.started_at = None
        self.stopped_at = None
        self._consumed = 0

    # -- lifecycle ------------------------------------------------------
    def start(self):
        if self._thread is not None:
            return self
        self._stop.clear()
        self.started_at = time.time()
        self.stopped_at = None
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="tick-engine")
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        self.stopped_at = time.time()
        return self

    def close(self):
        self.stop()
        for store in (self.tick_store, self.checkpoint_store):
            if store is not None:
                try:
                    store.close()
                except Exception:
                    pass
        self.hub.close()

    # -- pump -----------------------------------------------------------
    def _run(self):
        while not self._stop.is_set():
            try:
                batch = self.source.next_batch(max_ticks=256)
            except Exception:
                # A source that raises is paused, never fatal: the loop
                # keeps the engine alive so a transient venue blip does
                # not kill the whole stream.
                self._sleep(1.0)
                continue
            if batch:
                self._consume(batch)
            elif getattr(self.source, "finished", False):
                # End of tape: drain and idle until stopped.
                self._sleep(0.5)
            else:
                self._sleep(0.02)

    def _consume(self, ticks):
        self._consumed += len(ticks)
        for tick in ticks:
            self.hub.publish(tick)
            if self.tick_store is not None:
                try:
                    self.tick_store.submit(tick)
                except Exception:
                    pass
            if self.scorer is not None:
                try:
                    self.scorer.on_tick(tick)
                except Exception:
                    pass
            closed = self.agg.add(tick)
            if closed is not None and self.checkpoint_store is not None:
                try:
                    self.checkpoint_store.submit(closed)
                except Exception:
                    pass

    def _sleep(self, seconds):
        self._stop.wait(seconds)

    # -- replay control ---------------------------------------------------
    def start_replay(self, path, realtime=False):
        """Swap the source for a JSONL tape and restart the pump."""
        self.stop()
        self.source = build_source("replay", path=path, realtime=realtime)
        return self.start()

    def mode(self):
        if self.started_at is None:
            return "OFFLINE"
        return {"sim": "SIM", "replay": "REPLAY", "websocket": "LIVE",
                "kraken": "LIVE", "coinbase": "LIVE",
                "http_poll": "LIVE"}.get(
            getattr(self.source, "name", "sim"), "LIVE")

    def status(self):
        hub = self.hub.status()
        return {
            "mode": self.mode(),
            "source": self.source.status() if self.source else None,
            "uptime_s": (int(time.time() - self.started_at)
                         if self.started_at else 0),
            "consumed": self._consumed,
            "hub": hub,
            "store": self.tick_store.status()
            if self.tick_store is not None else None,
            "checkpoint": self.checkpoint_store.status()
            if self.checkpoint_store is not None else None,
            "candles_open": len(self.agg.current()),
        }


# ---------------------------------------------------------------- singletons

_ENGINE = None
_ENGINE_LOCK = threading.Lock()


def build_engine(store_kind=None, source_kind=None, symbols=None, seed=None,
                 **kw):
    """Build a TickEngine from environment/config, honouring the defaults.

    Default source is the deterministic simulator with `MAFUTANI_TICKS_SEED`
    (default 1) and symbols from `MAFUTANI_TICKS_SYMBOLS` (default a small
    dev set). Operators point `MAFUTANI_TICKS_SOURCE` at `websocket`,
    `http_poll` or `replay` in production; `MAFUTANI_TICKS_STORE` picks the
    hot store; `MAFUTANI_CHECKPOINT_URL` enables Neon checkpoint push.
    """
    from .store import build_store
    source_kind = source_kind or os.environ.get("MAFUTANI_TICKS_SOURCE", "sim")
    symbols = symbols or [s.strip() for s in os.environ.get(
        "MAFUTANI_TICKS_SYMBOLS",
        "BTCUSD,ETHUSD,EURUSD,GBPUSD,XAUUSD,MFTUSD").split(",") if s.strip()]
    if seed is None:
        try:
            seed = int(os.environ.get("MAFUTANI_TICKS_SEED", "1"))
        except Exception:
            seed = 1
    if source_kind == "kraken" and not kw.get("url"):
        kw["url"] = os.environ.get("MAFUTANI_WS_URL") or None
    if source_kind == "coinbase" and not kw.get("url"):
        kw["url"] = os.environ.get(
            "MAFUTANI_WS_URL", "wss://ws-feed.exchange.coinbase.com")
    source = build_source(source_kind, symbols=symbols, seed=seed, **kw)
    store = None
    checkpoint = None
    if store_kind is None:
        store_kind = os.environ.get("MAFUTANI_TICKS_STORE", "")
    if store_kind and store_kind != "null":
        try:
            store = build_store(store_kind)
        except Exception:
            # A misconfigured store must not prevent the stream from
            # running; it is recorded as absent (status shows it).
            store = None
    checkpoint_url = os.environ.get("MAFUTANI_CHECKPOINT_URL", "")
    if checkpoint_url:
        try:
            checkpoint = build_store("neon_checkpoint",
                                     endpoint=checkpoint_url)
        except Exception:
            checkpoint = None
    elif os.environ.get("MAFUTANI_CANDLES_LOCAL", "1") != "0":
        # No Neon checkpoint target: persist closed 1m candles into the
        # app's own candles_1m table so the edge's charts serve real 1m
        # bars from the live stream instead of falling back to daily.
        try:
            from .store import LocalCandleStore
            checkpoint = LocalCandleStore()
        except Exception:
            checkpoint = None
    return TickEngine(source, tick_store=store, checkpoint_store=checkpoint)


def get_engine():
    """Process-local engine singleton; creates one on first use."""
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is None:
            _ENGINE = build_engine()
        return _ENGINE


def engine_enabled():
    """True only when MAFUTANI_TICKS_ENABLED=1.

    Deliberately independent of MAFUTANI_NO_FEED, which governs the
    legacy 30s quote poller: an edge node that disables the old poller
    still wants the tick engine, and a test host that sets NO_FEED for
    determinism enables the engine explicitly if it wants it. Two knobs
    for two subsystems.
    """
    return os.environ.get("MAFUTANI_TICKS_ENABLED", "0") == "1"
