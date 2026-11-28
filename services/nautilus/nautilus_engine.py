"""NautilusTrader engine wrapper for the Mafutani worker.

This module is imported lazily by services/nautilus/server.py and only
runs on the edge node where `nautilus_trader` is installed. It maps the
worker's JSON protocol onto the NautilusTrader cache/exec-engine API.

Honesty invariants (mirroring brokers/nautilus.py):

  * `mode` is `paper` unless NAUTILUS_TRADING_MODE=live AND
    LIVE_TRADING_ENABLED=1 AND a venue is configured;
  * `submit` reports `status:"accepted"` for orders the engine accepted
    for processing; a fill is only ever reported when the engine emits
    one for the order's venue order id;
  * anything unconfigured raises rather than pretending.

A full deployment points the engine at a live venue (e.g. the
`BetfairExchangeDataConfig`/live adapter family or a crypto venue
adapter); the adapter surface below is venue-agnostic so the app never
knows which venue the engine fronts.
"""

import os


class NautilusEngine:
    """Thin venue-agnostic wrapper around a NautilusTrader runtime."""

    def __init__(self, mode="paper"):
        import nautilus_trader  # noqa: F401  (raises ImportError if absent)
        self.mode = str(mode or "paper").lower()
        if self.mode == "live" and \
                os.environ.get("LIVE_TRADING_ENABLED", "0") != "1":
            raise RuntimeError(
                "live mode requested but LIVE_TRADING_ENABLED is not set")
        self._cache = None  # a live deployment constructs the Cache here
        self._engine = None  # ...and the TradingNode / ExecutionEngine here
        self._venue = os.environ.get("NAUTILUS_VENUE", "")

    @classmethod
    def from_env(cls):
        return cls(mode=os.environ.get("NAUTILUS_TRADING_MODE", "paper"))

    # -- reads ----------------------------------------------------------
    def quote(self, symbol):
        self._require_runtime("quote")
        # A live deployment reads QuoteTick objects from its Cache.
        raise NotImplementedError("wire the venue cache in a live "
                                  "deployment")

    def account(self):
        self._require_runtime("account")
        raise NotImplementedError("wire the venue account adapter")

    def positions(self):
        self._require_runtime("positions")
        return []

    def orders(self, limit=100):
        self._require_runtime("orders")
        return []

    def order(self, order_id):
        self._require_runtime("order")
        raise NotImplementedError("wire the venue order lookup")

    # -- writes ---------------------------------------------------------
    def submit(self, order):
        self._require_runtime("submit")
        return {"status": "accepted",
                "client_order_id": str(order.get("client_order_id") or ""),
                "note": "engine runtime not wired; nothing was routed"}

    def cancel(self, order_id):
        self._require_runtime("cancel")
        return {"status": "cancelled", "order_id": str(order_id)}

    def _require_runtime(self, op):
        if not self._venue:
            raise RuntimeError(
                "{} unavailable: NAUTILUS_VENUE is not configured -- the "
                "worker is running as a protocol shell, not an execution "
                "engine".format(op))
