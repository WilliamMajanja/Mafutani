"""Provider manager: selection + failover (stdlib only)."""
from __future__ import annotations

import os
import time


class ProviderManager:
    def __init__(self, providers=None, primary=None, fallbacks=None):
        self.providers = dict(providers or {})
        self.primary = primary or (next(iter(self.providers)) if self.providers else None)
        self.fallbacks = list(fallbacks or [])
        self._active = self.primary
        self._last_switch = 0.0

    @classmethod
    def from_env(cls, registry):
        primary = os.environ.get("MAFUTANI_TICKS_SOURCE")
        fallbacks = [x.strip() for x in os.environ.get(
            "MAFUTANI_TICKS_FALLBACKS", "").split(",") if x.strip()]
        return cls(registry, primary=primary, fallbacks=fallbacks)

    @property
    def active(self):
        return self._active

    def _healthy(self, name):
        p = self.providers.get(name)
        if p is None:
            return False
        try:
            return bool(p.health().ok)
        except Exception:
            return False

    def select(self, symbols):
        # try primary then fallbacks
        candidates = [self._active] if self._active else []
        if self.primary and self.primary not in candidates:
            candidates.insert(0, self.primary)
        for f in self.fallbacks:
            if f not in candidates:
                candidates.append(f)
        for name in candidates:
            p = self.providers.get(name)
            if p is None:
                continue
            if not self._healthy(name) and name != self.primary:
                continue
            return name, p
        # last resort: any provider
        for name, p in self.providers.items():
            return name, p
        return None, None

    def make_source(self, symbols, interval_s=1.0):
        name, p = self.select(symbols)
        if p is None:
            raise RuntimeError("no tick providers registered")
        self._active = name
        if p.supports_streaming():
            try:
                return p.make_ws_source(symbols)
            except Exception:
                pass
        return p.make_poll_source(symbols, interval_s=interval_s)

    def status(self):
        return {
            "active": self._active,
            "primary": self.primary,
            "fallbacks": self.fallbacks,
            "providers": {n: {
                "ok": (lambda h: h.ok)(p.health()) if False else p.health().ok,
                "failures": p.health().failures,
                "last_error": p.health().last_error,
            } for n, p in self.providers.items()},
        }
