"""Lightweight adversarial/fuzz tests for input validators (stdlib only).

These are *negative* tests: they feed malformed/random inputs to the
validators hardened in the 2026-11-09 audit and assert that (a) nothing
raises, (b) invalid input is rejected, (c) idempotency/dedup invariants
hold. They are not a substitute for a real fuzzer, but they pin the
"bad input never crashes the request path" property.
"""
import os
import random
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from api.routes import _validate_peer_url  # noqa: E402
from minting import mpesa_offramp as mo  # noqa: E402


class TestValidatePeerUrlFuzz(unittest.TestCase):
    def setUp(self):
        random.seed(12345)
        os.environ.pop("MAFUTANI_SYNC_PEER_ALLOWLIST", None)
        os.environ.pop("MAFUTANI_SYNC_ALLOW_PRIVATE", None)

    def test_never_raises_on_random_strings(self):
        cases = ["".join(random.choice("abc:/?&#=0123456789.-_") for _ in range(random.randint(0, 80)))
                 for _ in range(300)]
        cases += ["", "http://", "https://", "ftp://x", "file:///etc/passwd",
                  "http://127.0.0.1", "http://[::1]", "http://localhost",
                  "http://169.254.169.254", "http://example.com:99999",
                  None, 123, object()]
        for c in cases:
            try:
                ok, reason = _validate_peer_url(c)
            except Exception as e:
                self.fail("raised on %r: %s" % (c, e))
            self.assertIsInstance(ok, bool)
            self.assertIsInstance(reason, str)

    def test_private_targets_rejected_by_default(self):
        for u in ("http://127.0.0.1/x", "http://localhost/x",
                  "http://10.0.0.1/x", "http://192.168.1.1/x",
                  "http://169.254.169.254/x"):
            ok, _ = _validate_peer_url(u)
            self.assertFalse(ok, u)

    def test_non_http_schemes_rejected(self):
        for u in ("ftp://example.com", "file:///etc/passwd", "javascript:alert(1)",
                  "gopher://example.com", ""):
            ok, _ = _validate_peer_url(u)
            self.assertFalse(ok, u)


class TestRecordCallbackFuzz(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp()
        self.db = os.path.join(self._tmp, "t.db")
        self.conn = sqlite3.connect(self.db)
        self.conn.row_factory = sqlite3.Row
        mo.ensure_schema(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_never_raises_on_random_payloads(self):
        random.seed(999)
        for _ in range(200):
            payload = {
                "Result": {
                    "ConversationID": random.choice(["", "CONV1", None, 123]),
                    "OriginatorConversationID": random.choice(["", "ORIG1", None]),
                    "ResultCode": random.choice([0, 1, "0", None, "abc"]),
                },
                "extra": "".join(random.choice("ab") for _ in range(random.randint(0, 50))),
            }
            try:
                r = mo.record_callback(self.conn, payload)
            except Exception as e:
                self.fail("raised: %s" % e)
            self.assertTrue(r.get("ok"))

    def test_idempotent_dedup(self):
        p = {"Result": {"ConversationID": "C1", "OriginatorConversationID": "O1",
                        "ResultCode": "0"}}
        r1 = mo.record_callback(self.conn, p)
        r2 = mo.record_callback(self.conn, p)
        self.assertEqual(r1["callback_id"], r2["callback_id"])
        self.assertFalse(r1.get("duplicate"))
        self.assertTrue(r2.get("duplicate"))

    def test_non_dict_payload_handled(self):
        for bad in (None, "string", 42, [1, 2], {"raw": "x" * 5000}):
            r = mo.record_callback(self.conn, bad)
            self.assertTrue(r.get("ok"))


if __name__ == "__main__":
    unittest.main()