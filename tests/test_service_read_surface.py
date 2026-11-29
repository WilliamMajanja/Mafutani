"""Regression tests for the read-service surface.

Locks in the refactor: the trusted-proxy token works for EXACTLY the
read-only market-data paths, never for mutating or account paths, and
the single shared gate (_require_read) authorizes the token without a
session. These are the properties that kept breaking when endpoints
were added one by one.
"""

import os
import unittest


class FakeH:
    def __init__(self, path, token=None):
        self.path = path
        self.headers = {"X-Mafutani-Token": token} if token else {}


class ServiceReadSurfaceTests(unittest.TestCase):
    TOKEN = "svc-test-token-9b1fb5a4"

    def setUp(self):
        os.environ["MAFUTANI_CHAIN_SERVICE_TOKEN"] = self.TOKEN

    def tearDown(self):
        os.environ.pop("MAFUTANI_CHAIN_SERVICE_TOKEN", None)

    def test_every_declared_read_path_accepts_the_token(self):
        from api.routes import Router
        r = Router()
        # History + inference + all market-data reads: the hosted proxy
        # depends on every one of these being token-authorized.
        for p in Router._SERVICE_READ_PATHS:
            self.assertTrue(r._is_service_read(FakeH(p, self.TOKEN)),
                            "token must authorize " + p)
            self.assertFalse(r._is_service_read(FakeH(p, "wrong-token")),
                             "wrong token on " + p)
            self.assertFalse(r._is_service_read(FakeH(p, None)),
                             "no token on " + p)

    def test_read_paths_cover_history_and_inference(self):
        from api.routes import Router
        for p in ("/api/history", "/api/inference/longterm"):
            self.assertIn(p, Router._SERVICE_READ_PATHS)

    def test_mutating_and_account_paths_never_accept_the_token(self):
        from api.routes import Router
        r = Router()
        for p in ("/api/orders", "/api/auth/login", "/api/chain/send",
                  "/api/admin/settings", "/api/backtests",
                  "/api/portfolio", "/api/me"):
            self.assertFalse(r._is_service_read(FakeH(p, self.TOKEN)),
                             "token must NOT authorize " + p)

    def test_shared_read_gate_authorizes_service_token(self):
        from api.routes import Router
        r = Router()
        # No session, valid token: the single shared gate passes.
        self.assertTrue(r._require_read(
            None, FakeH("/api/quotes", self.TOKEN)))

    def test_token_disabled_without_operator_secret(self):
        os.environ.pop("MAFUTANI_CHAIN_SERVICE_TOKEN", None)
        from api.routes import Router
        r = Router()
        self.assertFalse(r._is_service_read(
            FakeH("/api/quotes", self.TOKEN)))
        # A node with no shared secret set must not let the token in
        # even for the read paths.
        os.environ["MAFUTANI_CHAIN_SERVICE_TOKEN"] = self.TOKEN


if __name__ == "__main__":
    unittest.main(verbosity=2)
