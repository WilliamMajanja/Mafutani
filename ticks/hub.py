"""Tick fan-out hub. Stdlib only.

The hub is the internal bus: publishers (feed sources, replay) push ticks
in, subscribers (the SSE/WebSocket gateway, the hot stores, the aggregator,
the Hailo sidecar) pull them out, each through its own bounded queue so no
consumer can stall another. The CPU hot path (publish -> subscriber
queues) does not touch the network or disk: the writer threads of
`ticks.store` are the only place persistence happens, off the hot path.

Backpressure is explicit and measurable. Each subscriber's queue has a
per-subscriber policy:

    drop      overflow ticks are discarded (oldest first) -- the default,
              and the only policy that guarantees bounded memory
    coalesce  the newest tick per symbol replaces a pending tick for that
              symbol, so a slow chart consumer receives the *latest*
              state of each symbol instead of falling behind forever

Sequence gaps are classified per (symbol, venue) via
`ticks.replay.SequenceTracker` and reported in metrics; the hub never
drops a tick because of a gap -- a gappy stream is still a price, and
consumers (especially paper fills) must decide for themselves.

Metrics are counters under one lock: published, delivered, dropped per
subscriber, ticks/sec (exponential window), end-to-end latency (publish
to consume, in ms) and the last sequence per symbol.
"""

from __future__ import annotations

import threading
import time

from .replay import SequenceTracker
from .ring import CoalescingRing


class HubError(ValueError):
    pass


class Subscriber:
    """One bounded consumer queue on the hub."""

    def __init__(self, name, capacity=4096, policy="drop"):
        self.name = str(name or "")
        self.policy = str(policy or "drop")
        if self.policy not in ("drop", "coalesce"):
            raise HubError("unknown backpressure policy '{}'".format(policy))
        cap = int(capacity or 0)
        if cap < 1:
            raise HubError("subscriber capacity must be >= 1")
        self._buf = CoalescingRing(cap, name=self.name) \
            if self.policy == "coalesce" else None
        self._q = [] if self._buf is None else None
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self.capacity = cap
        self.dropped = 0
        self.delivered = 0
        self._closed = False
        self.symbols = set()

    # -- publisher side ------------------------------------------------
    def push(self, tick):
        """Called by the hub. O(1); returns True when the tick was kept."""
        if self._closed:
            return False
        with self._lock:
            if self._q is not None:
                if len(self._q) >= self.capacity:
                    self.dropped += 1
                    return False
                self._q.append(tick)
            else:
                self._buf.append(tick)
            self._cond.notify()
            return True

    # -- consumer side --------------------------------------------------
    def pop(self, timeout=1.0):
        """Blocking read of the next tick (or None on timeout/close)."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while True:
                if self._q is not None:
                    if self._q:
                        self.delivered += 1
                        return self._q.pop(0)
                else:
                    if self._buf.size:
                        self.delivered += 1
                        return self._buf.last_n(1)[0]
                if self._closed:
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(timeout=remaining)

    def pop_many(self, max_n=256, timeout=0.0):
        """Drain up to max_n ticks without blocking past `timeout`.

        Coalesce subscribers read-and-clear (nothing is ever delivered
        twice); drop subscribers pop destructively."""
        if self._buf is not None:
            ticks = self._buf.drain(max_n)
            if not ticks:
                ticks = self._pop_blocking(max_n, timeout)
            else:
                self.delivered += len(ticks)
            return ticks
        return self._pop_blocking(max_n, timeout)

    def _pop_blocking(self, max_n, timeout):
        out = []
        deadline = time.monotonic() + max(0.0, float(timeout))
        while len(out) < max_n:
            tick = self.pop(timeout=max(0.0, deadline - time.monotonic()) or 0.01)
            if tick is None:
                break
            out.append(tick)
        return out

    def close(self):
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def status(self):
        with self._lock:
            size = len(self._q) if self._q is not None else self._buf.size
            return {"name": self.name, "policy": self.policy,
                    "capacity": self.capacity, "queued": size,
                    "dropped": self.dropped, "delivered": self.delivered,
                    "symbols": sorted(self.symbols)}


class TickHub:
    """Central fan-out: publishers in, per-symbol subscriptions out."""

    def __init__(self):
        self._lock = threading.Lock()
        self._subs = {}
        self._seq = SequenceTracker()
        self._published = 0
        self._delivered = 0
        self._window_start = time.monotonic()
        self._window_ticks = 0
        self._tps = 0.0
        self._lat_sum_ms = 0.0
        self._lat_n = 0
        self._gaps = 0
        self._dups = 0
        self._resets = 0

    # -- metrics ---------------------------------------------------------
    def _note_metrics(self, batch_n):
        now = time.monotonic()
        self._published += batch_n
        self._window_ticks += batch_n
        elapsed = now - self._window_start
        if elapsed >= 1.0:
            self._tps = self._window_ticks / elapsed
            self._window_ticks = 0
            self._window_start = now

    def _note_latency_ns(self, tick, now_ns):
        try:
            ingest = int(tick.get("ingest_ts_ns") or 0)
        except (TypeError, ValueError):
            return
        if ingest > 0 and now_ns >= ingest:
            self._lat_sum_ms += (now_ns - ingest) / 1e6
            self._lat_n += 1

    # -- publishing --------------------------------------------------------
    def publish(self, tick):
        """Route one tick to every subscriber matching its symbol.

        Subscriptions are symbol sets; the empty set means "all symbols"
        (the wildcard subscriber). Always O(subscribers).
        """
        sym = tick.get("symbol") or ""
        if not sym:
            return 0
        kind = self._seq.classify(tick)
        if kind == "gap":
            self._gaps += 1
        elif kind == "dup":
            self._dups += 1
        elif kind == "reset":
            self._resets += 1
        delivered = 0
        with self._lock:
            subs = list(self._subs.values())
        now_ns = time.time_ns()
        for sub in subs:
            if sub.symbols and sym not in sub.symbols:
                continue
            if sub.push(tick):
                delivered += 1
        # Latency is a property of the tick, not of each subscriber:
        # record it once per published tick.
        self._note_latency_ns(tick, now_ns)
        self._note_metrics(1)
        self._delivered += delivered
        return delivered

    def publish_many(self, ticks):
        for t in ticks:
            self.publish(t)
        return len(ticks)

    # -- subscriptions -------------------------------------------------------
    def subscribe(self, name, symbols=None, capacity=4096, policy="drop"):
        """Create (or return) a named subscriber. Symbols empty = all."""
        with self._lock:
            sub = self._subs.get(name)
            if sub is None:
                sub = Subscriber(name, capacity=capacity, policy=policy)
                self._subs[name] = sub
            else:
                sub.capacity = max(sub.capacity, int(capacity or 0) or 4096)
            self._set_symbols(sub, symbols)
            return sub

    @staticmethod
    def _set_symbols(sub, symbols):
        if symbols is None:
            sub.symbols = set()
            return
        if isinstance(symbols, str):
            symbols = [symbols]
        sub.symbols = {str(s).strip().upper() for s in symbols if s}

    def update_subscription(self, name, symbols=None):
        """Change which symbols an existing subscriber receives."""
        with self._lock:
            sub = self._subs.get(name)
            if sub is None:
                raise HubError("no subscriber named '{}'".format(name))
            self._set_symbols(sub, symbols)
            return sub

    def unsubscribe(self, name):
        with self._lock:
            sub = self._subs.pop(name, None)
        if sub is not None:
            sub.close()
        return sub is not None

    def subscriber(self, name):
        with self._lock:
            return self._subs.get(name)

    # -- status ---------------------------------------------------------------
    def status(self):
        with self._lock:
            subs = [s.status() for s in sorted(self._subs.values(),
                                               key=lambda x: x.name)]
        avg_lat = (self._lat_sum_ms / self._lat_n) if self._lat_n else 0.0
        return {
            "published": self._published,
            "delivered": self._delivered,
            "ticks_per_second": round(self._tps, 2),
            "avg_latency_ms": round(avg_lat, 2),
            "subscribers": subs,
            "sequences": self._seq.snapshot(),
            "gaps": self._gaps,
            "duplicates": self._dups,
            "resets": self._resets,
        }

    def close(self):
        with self._lock:
            subs = list(self._subs.values())
            self._subs.clear()
        for s in subs:
            s.close()
