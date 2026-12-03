"""Base contract for tick providers (stdlib only)."""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class ProviderCapabilities:
    asset_classes: tuple = ()   # equities, crypto, fx, metals, indices
    has_websocket: bool = False
    has_rest: bool = True
    requires_key: bool = False
    free_tier: bool = True
    rate_limit_per_min: int = 0


@dataclass
class ProviderHealth:
    ok: bool = True
    last_ok: float = 0.0
    failures: int = 0
    last_error: str = ""
    latency_ms: float = 0.0


class TicksProvider(ABC):
    name = "provider"

    def __init__(self):
        self._health = ProviderHealth()

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities()

    def health(self) -> ProviderHealth:
        return self._health

    def mark_ok(self, latency_ms=0.0):
        self._health.ok = True
        self._health.last_ok = time.time()
        self._health.latency_ms = float(latency_ms)

    def mark_fail(self, err=""):
        self._health.ok = False
        self._health.failures += 1
        self._health.last_error = str(err)[:200]

    @abstractmethod
    def fetch_book(self, symbol):
        """Return {bid, ask, last, volume} or None for one symbol (REST)."""
        raise NotImplementedError

    def make_poll_source(self, symbols, interval_s=1.0):
        from ticks.sources import HttpPollSource
        def fetch(sym):
            return self.fetch_book(sym)
        return HttpPollSource(symbols, fetch, interval_s=interval_s,
                              venue=self.name)

    def make_ws_source(self, symbols):
        raise NotImplementedError("no websocket support")

    def supports_streaming(self):
        return False
