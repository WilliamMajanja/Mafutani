"""Tests for the MT5 -> NautilusTrader execution migration.

Covers: the registry's MT5 deprecation gate (off by default, explicit
opt-in), the deprecated flag in describe(), the NautilusBroker's live
gates (confirm/tier, acceptance-is-not-a-fill, 504 reconcile), and the
plaintext non-loopback refusal. The legacy MT5 adapter tests
(test_mt5_*.py) still exercise the adapter itself; this file pins the
*policy* around it.
"""

import os
import unittest

from brokers.base import (BrokerError, BrokerUnavailableError,
                          OrderRequest)
from brokers.registry import describe, get_broker


class RegistryDeprecationTests(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("MAFUTANI_ALLOW_DEPRECATED_MT5", None)

    def test_mt5_refused_without_opt_in(self):
        os.environ.pop("MAFUTANI_ALLOW_DEPRECATED_MT5", None)
        with self.assertRaises(Exception) as ctx:
            get_broker("mt5")
        self.assertIn("deprecated", str(ctx.exception).lower())

    def test_mt5_allowed_with_explicit_opt_in(self):
        os.environ["MAFUTANI_ALLOW_DEPRECATED_MT5"] = "1"
        # Building an MT5 broker with the opt-in set must not raise the
        # deprecation gate (it may fail later for other reasons, but the
        # gate itself opens only by explicit operator action).
        try:
            broker = get_broker("mt5")
            self.assertEqual(broker.name, "mt5")
        except Exception as e:
            # Acceptable only if the failure is NOT the deprecation gate.
            self.assertNotIn("deprecated", str(e).lower())

    def test_describe_flags_deprecation_and_lists_nautilus(self):
        names = {d["name"] for d in describe()}
        self.assertIn("nautilus", names)
        self.assertIn("mt5", names)
        by_name = {d["name"]: d for d in describe()}
        self.assertTrue(by_name["mt5"]["deprecated"])
        self.assertFalse(by_name["nautilus"]["deprecated"])
        self.assertIn("DEPRECATED", by_name["mt5"]["description"])

    def test_paper_never_deprecated(self):
        by_name = {d["name"]: d for d in describe()}
        self.assertFalse(by_name["paper"]["deprecated"])


class NautilusBrokerTests(unittest.TestCase):
    """Exercise the adapter's gates with a stubbed transport: the point
    is the policy, not the network."""

    def setUp(self):
        self._old_live = os.environ.get("LIVE_TRADING_ENABLED")
        os.environ["LIVE_TRADING_ENABLED"] = "1"

    def tearDown(self):
        if self._old_live is None:
            os.environ.pop("LIVE_TRADING_ENABLED", None)
        else:
            os.environ["LIVE_TRADING_ENABLED"] = self._old_live

    def _broker(self, **kw):
        from brokers.nautilus import NautilusBroker
        broker = NautilusBroker(**kw)
        calls = []

        def fake_call(cmd, timeout=None):
            calls.append(cmd)
            return {"ok": True, "data": {
                "status": "accepted", "order_id": "n-1",
                "client_order_id": cmd.get("order", {}).get(
                    "client_order_id", ""), "filled_qty": 0,
                "price": 1.0, "ts": 1}}
        broker._call = fake_call
        broker._calls = calls
        return broker

    def test_confirm_required_before_anything_is_queued(self):
        broker = self._broker(live=True, confirm=False,
                              tier_live_enabled=True)
        req = OrderRequest(symbol="BTCUSD", side="buy", qty=1,
                           type="market")
        with self.assertRaises(BrokerError) as ctx:
            broker.submit_order(req)
        self.assertIn("confirm", str(ctx.exception).lower())
        self.assertEqual(broker._calls, [])  # nothing reached the worker

    def test_tier_gate_enforced(self):
        broker = self._broker(live=True, confirm=True,
                              tier_live_enabled=False)
        req = OrderRequest(symbol="BTCUSD", side="buy", qty=1,
                           type="market")
        with self.assertRaises(BrokerError):
            broker.submit_order(req)
        self.assertEqual(broker._calls, [])

    def test_acceptance_reports_open_not_filled(self):
        broker = self._broker(live=True, confirm=True,
                              tier_live_enabled=True)
        req = OrderRequest(symbol="BTCUSD", side="buy", qty=1,
                           type="market")
        order = broker.submit_order(req)
        self.assertEqual(order.status, "open")
        self.assertFalse(order.raw.get("filled"))
        self.assertIn("acceptance is not a fill",
                      order.raw.get("note", ""))

    def test_worker_rejection_surfaces(self):
        from brokers.nautilus import NautilusBroker
        broker = NautilusBroker(live=True, confirm=True,
                                tier_live_enabled=True)

        def refuse(cmd, timeout=None):
            return {"ok": False, "error": "venue down"}
        broker._call = refuse
        req = OrderRequest(symbol="BTCUSD", side="buy", qty=1,
                           type="market")
        with self.assertRaises(BrokerError):
            broker.submit_order(req)

    def test_504_is_not_retryable(self):
        from brokers.nautilus import NautilusBroker
        import urllib.error

        class FakeHTTPError(urllib.error.HTTPError):
            def __init__(self):
                super().__init__("http://x", 504, "timeout", None, None)

            def read(self):
                return b'{"error": "may or may not have executed"}'

        broker = NautilusBroker(live=True, confirm=True,
                                tier_live_enabled=True)
        import urllib.request

        def boom(req, timeout=None):
            raise FakeHTTPError()
        broker._urlopen = boom  # not used; patch below instead
        # Patch urllib.request.urlopen via the module the adapter uses.
        import brokers.nautilus as mod
        orig = mod.urllib.request.urlopen
        mod.urllib.request.urlopen = boom
        try:
            with self.assertRaises(BrokerUnavailableError) as ctx:
                broker._call({"op": "ping"})
            self.assertEqual(ctx.exception.status, 504)
            self.assertIn("may or may not have executed",
                          str(ctx.exception).lower())
            self.assertFalse(ctx.exception.retryable)
        finally:
            mod.urllib.request.urlopen = orig

    def test_plaintext_non_loopback_refused(self):
        from brokers.nautilus import build
        with self.assertRaises(Exception) as ctx:
            build(url="http://evil.example.com:8041")
        self.assertIn("loopback", str(ctx.exception).lower())

    def test_worker_info_passthrough(self):
        broker = self._broker()
        self.assertEqual(broker._read({"op": "ping"})["status"],
                         "accepted")


class StreamCheckpointTests(unittest.TestCase):
    """The self-hosted checkpoint endpoint upserts aggregated candles
    into candles_1m with a token gate (same aggregation the Netlify port
    writes into Neon)."""

    def _router_and_handler(self):
        from data.db import connect
        from api.routes import Router
        conn = connect()
        router = Router()

        class H:
            def __init__(self, body):
                self._body = body
                self.command = "POST"
                self.path = "/api/stream/checkpoints"
                self.headers = {"Content-Length": str(len(body))}
                self.sent = None

                class RFile:
                    def __init__(self, data):
                        self._data = data

                    def read(self, n=-1):
                        return self._data
                self.rfile = RFile(body)

            def send_response(self, code, msg=None):
                self.sent = code

            def send_header(self, k, v):
                pass

            def end_headers(self):
                pass

            @property
            def wfile(self):
                return self

            def write(self, data):
                self.written = data
        return conn, router, H

    def test_checkpoint_upsert_roundtrip(self):
        import json
        conn, router, _H = self._router_and_handler()
        os.environ["MAFUTANI_CHECKPOINT_TOKEN"] = "test-token"
        try:
            h = _H(json.dumps({"token": "test-token", "candles": [
                {"symbol": "BTCUSD", "ts": 1900000000, "open": 1.0,
                 "high": 2.0, "low": 0.5, "close": 1.5, "volume": 7.0}]}))
            router._stream_checkpoints(conn, h)
            row = conn.execute(
                "SELECT * FROM candles_1m WHERE symbol = 'BTCUSD'"
                " AND ts = 1900000000").fetchone()
            self.assertIsNotNone(row)
            d = {k: row[k] for k in row.keys()}
            self.assertEqual(d["source"], "ticks")
            self.assertAlmostEqual(d["high"], 2.0)
            # Upsert path: same (symbol, ts) updates instead of erroring.
            h2 = _H(json.dumps({"token": "test-token", "candles": [
                {"symbol": "BTCUSD", "ts": 1900000000, "open": 1.0,
                 "high": 3.0, "low": 0.5, "close": 1.5, "volume": 8.0}]}))
            router._stream_checkpoints(conn, h2)
            row2 = conn.execute(
                "SELECT * FROM candles_1m WHERE symbol = 'BTCUSD'"
                " AND ts = 1900000000").fetchone()
            self.assertAlmostEqual(row2["high"], 3.0)
        finally:
            os.environ.pop("MAFUTANI_CHECKPOINT_TOKEN", None)
            conn.close()

    def test_bad_token_refused(self):
        import json
        conn, router, _H = self._router_and_handler()
        os.environ["MAFUTANI_CHECKPOINT_TOKEN"] = "test-token"
        try:
            h = _H(json.dumps({"token": "wrong", "candles": [
                {"symbol": "BTCUSD", "ts": 1900000000, "open": 1.0,
                 "high": 2.0, "low": 0.5, "close": 1.5, "volume": 7.0}]}))
            router._stream_checkpoints(conn, h)
            self.assertEqual(h.sent, 403)
        finally:
            os.environ.pop("MAFUTANI_CHECKPOINT_TOKEN", None)
            conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
