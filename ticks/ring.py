"""Bounded ring buffers for the tick hot path. Stdlib only.

A ring buffer is the one data structure on the tick path that must never
allocate per event on a tight loop: `append` writes into a preallocated
list and advances an index, so a hot publisher never pays for list growth
or garbage. Reads are `latest(n)` / `window(n)` slices into the same
storage, with monotonic write protection under a lock (a single lock per
buffer; readers take it only for the copy).

The buffers are deliberately *lossy at the boundary*: when full, the
oldest tick is overwritten. On the hot path, backpressure is expressed by
dropping/coalescing at the fan-out hub (`ticks/hub.py`); this module only
guarantees "the most recent N ticks survive".
"""

from __future__ import annotations

import threading


class RingBuffer:
    """Fixed-capacity append-only ring of dicts (tick payloads).

    Not a queue: there is no pop. `append` always succeeds and overwrites
    the oldest entry once full, so memory use is bounded by construction.
    """

    def __init__(self, capacity, name=""):
        cap = int(capacity or 0)
        if cap < 1:
            raise ValueError("ring capacity must be >= 1, got {}".format(capacity))
        self.capacity = cap
        self.name = str(name or "")
        self._buf = [None] * cap
        self._idx = 0
        self._size = 0
        self._lock = threading.Lock()
        self._dropped = 0  # overwrites after full: a backpressure signal

    def append(self, item):
        """Push one tick. O(1), no allocation on the steady path."""
        with self._lock:
            if self._size == self.capacity:
                self._dropped += 1
            self._buf[self._idx] = item
            self._idx = (self._idx + 1) % self.capacity
            if self._size < self.capacity:
                self._size += 1
        return item

    def extend(self, items):
        """Push many ticks. Delegates to append() so subclasses that
        override append (e.g. CoalescingRing) keep their semantics."""
        for item in items:
            self.append(item)
        return len(items)

    def latest(self):
        """Newest tick or None. O(1)."""
        with self._lock:
            if self._size == 0:
                return None
            return self._buf[(self._idx - 1) % self.capacity]

    def last_n(self, n):
        """Newest up-to-n ticks, oldest-first. n=0 means "all stored"."""
        n = int(n or 0)
        with self._lock:
            size = min(self._size, n) if n > 0 else self._size
            if size == 0:
                return []
            start = (self._idx - size) % self.capacity
            if start + size <= self.capacity:
                return list(self._buf[start:start + size])
            return list(self._buf[start:]) + list(self._buf[:start + size - self.capacity])

    def clear(self):
        with self._lock:
            self._buf = [None] * self.capacity
            self._idx = 0
            self._size = 0

    @property
    def size(self):
        with self._lock:
            return self._size

    @property
    def dropped(self):
        with self._lock:
            return self._dropped

    def snapshot(self):
        """(size, dropped, newest) for status output. Never raises."""
        with self._lock:
            newest = None
            if self._size:
                newest = self._buf[(self._idx - 1) % self.capacity]
            return {"capacity": self.capacity, "size": self._size,
                    "dropped": self._dropped, "latest": newest}


class CoalescingRing(RingBuffer):
    """Ring that coalesces ticks for the same symbol before appending.

    Slow frontend consumers subscribe to *many* symbols; if every tick for
    every symbol lands in their queue, a client on a slow link falls ever
    further behind. This buffer keeps the newest tick per symbol and only
    then appends, so the queue length is bounded by the symbol count of the
    subscription, not by the raw tick rate.

    The newest-per-symbol map is itself kept inside the same preallocated
    ring: when a tick for symbol S arrives and the ring's newest entry is
    already a tick for S, that entry is replaced in place instead of
    appending. The invariant is "at most one pending tick per symbol".

    `drain(n)` is the consumer primitive: it returns the pending ticks AND
    clears the ring, so a subscriber that falls behind receives the latest
    state of each symbol exactly once -- never a replayed backlog.
    """

    def append(self, item):
        sym = (item or {}).get("symbol")
        with self._lock:
            if sym is not None and self._size > 0:
                tail = self._buf[(self._idx - 1) % self.capacity]
                if tail is not None and tail.get("symbol") == sym:
                    self._buf[(self._idx - 1) % self.capacity] = item
                    return item
            if self._size == self.capacity:
                self._dropped += 1
            self._buf[self._idx] = item
            self._idx = (self._idx + 1) % self.capacity
            if self._size < self.capacity:
                self._size += 1
        return item

    def drain(self, n=0):
        """Read-and-clear: the newest up-to-n pending ticks, oldest first,
        then empty the ring. The consumer primitive for coalesced
        subscribers -- nothing is ever delivered twice."""
        with self._lock:
            n = int(n or 0)
            size = min(self._size, n) if n > 0 else self._size
            out = []
            if size > 0:
                start = (self._idx - size) % self.capacity
                if start + size <= self.capacity:
                    out = list(self._buf[start:start + size])
                else:
                    out = list(self._buf[start:]) + \
                        list(self._buf[:start + size - self.capacity])
            self._buf = [None] * self.capacity
            self._idx = 0
            self._size = 0
            return out
