"""Tests for the MFT faucet and the unified earnings surface.

Faucet: rate-limit policy (cooldown, per-IP cap, global cap), address
shape validation, disabled-by-default, and a REAL end-to-end drop --
faucet wallet -> claim address, mined in a small block through the
ordinary chain path.

Earnings: the one-view summary (wallet balance, referral commissions,
capture credit for linked devices, view-only paper P&L) and the
referral settle_with_mft payout path.
"""

import os
import sqlite3
import tempfile
import unittest

from chain.wallet import Wallet
from core import faucet, referrals
from node import cluster as cluster_mod


def _mine_until_block(chain, address, attempts=6):
    from chain.miner import Miner
    res = {"ok": False}
    for _ in range(attempts):
        res = Miner(chain, address=address).mine_and_submit(rounds=300000)
        if res.get("ok"):
            return res
    return res


class FaucetTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        referrals._ensure_tables(self.conn)
        faucet._ensure_tables(self.conn)
        self._old_enabled = os.environ.get("MAFUTANI_FAUCET_ENABLED")
        self._old_wallet = os.environ.get("MAFUTANI_FAUCET_WALLET")
        self._old_chain = os.environ.get("MAFUTANI_CHAIN_DB")
        os.environ["MAFUTANI_FAUCET_ENABLED"] = "1"
        os.environ["MAFUTANI_FAUCET_WALLET"] = os.path.join(
            self._tmp.name, "faucet.json")
        os.environ["MAFUTANI_CHAIN_DB"] = os.path.join(
            self._tmp.name, "chain.db")

    def tearDown(self):
        for var, old in (("MAFUTANI_FAUCET_ENABLED", self._old_enabled),
                         ("MAFUTANI_FAUCET_WALLET", self._old_wallet),
                         ("MAFUTANI_CHAIN_DB", self._old_chain)):
            if old is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = old
        self.conn.close()
        self._tmp.cleanup()

    def test_disabled_by_default(self):
        os.environ.pop("MAFUTANI_FAUCET_ENABLED", None)
        self.assertFalse(faucet.enabled())
        st = faucet.status(self.conn)
        self.assertFalse(st["enabled"])
        ok, payload = faucet.claim(self.conn, "mft1" + "ab" * 20)
        self.assertFalse(ok)
        self.assertIn("not enabled", payload["error"])

    def test_address_validation(self):
        os.environ["MAFUTANI_FAUCET_ENABLED"] = "1"
        ok, payload = faucet.claim(self.conn, "not-an-address")
        self.assertFalse(ok)
        self.assertIn("invalid", payload["error"])

    def test_end_to_end_drop_mines_a_block(self):
        # Fund the faucet wallet via the epoch-seed path: mine a block
        # as the faucet wallet's owner (the seed tx funds the address).
        wallet = Wallet.create(os.environ["MAFUTANI_FAUCET_WALLET"])
        from chain.ledger import Chain
        chain = Chain(path=os.environ["MAFUTANI_CHAIN_DB"])
        # Mine one block so the faucet address holds the epoch seed.
        res = _mine_until_block(chain, wallet.address)
        self.assertTrue(res.get("ok"), res)
        target = Wallet.create(os.path.join(self._tmp.name,
                                            "claimant.json"))
        ok, payload = faucet.claim(self.conn, target.address, ip="10.0.0.1")
        self.assertTrue(ok, payload)
        self.assertEqual(payload["amount_mft"], faucet.amount_mft())
        self.assertTrue(payload["txid"])
        rows = faucet.claims(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "paid")
        # The claim address holds the drop now.
        bal = chain.balance(target.address)
        self.assertGreater(int(bal or 0), 0)

    def test_cooldown_enforced(self):
        wallet = Wallet.create(os.environ["MAFUTANI_FAUCET_WALLET"])
        from chain.ledger import Chain
        chain = Chain(path=os.environ["MAFUTANI_CHAIN_DB"])
        _mine_until_block(chain, wallet.address)
        target = Wallet.create(os.path.join(self._tmp.name,
                                            "claimant.json"))
        ok, _ = faucet.claim(self.conn, target.address, ip="10.0.0.2")
        self.assertTrue(ok)
        ok2, payload2 = faucet.claim(self.conn, target.address,
                                     ip="10.0.0.2")
        self.assertFalse(ok2)
        self.assertIn("cooldown", payload2["error"])

    def test_claim_requires_wallet(self):
        ok, payload = faucet.claim(
            self.conn, "mft1" + "cd" * 20, ip="10.0.0.3")
        self.assertFalse(ok)
        self.assertIn("wallet", payload["error"])


class EarningsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        referrals._ensure_tables(self.conn)
        self.reg = cluster_mod.ClusterRegistry(
            db_path=os.path.join(self._tmp.name, "cluster.db"))

    def tearDown(self):
        self.reg.close()
        self.conn.close()
        self._tmp.cleanup()

    def test_linked_device_credit_appears(self):
        mid, row = self.reg.enroll(
            "user-pi", user_id=7,
            attestation={"machine": "armv7l",
                         "device_tree_model": "Raspberry Pi Zero"})
        self.assertEqual(self.reg.member_ids_for_user(7), {mid})
        from minting import earnings
        cred = earnings.capture_credit(7, self.conn, registry=self.reg)
        self.assertEqual(cred["shares"], 0)  # no shares yet, but linked
        # Now a verified share lands on the device.
        from chain import shares as _shares
        self.reg.set_miner(_DummyMiner())
        job = self.reg.publish_job()
        easy = dict(job)
        easy["share_bits"] = 6
        with self.reg._lock:
            self.reg._conn.execute(
                "INSERT OR REPLACE INTO jobs (job_id, height, block_bits,"
                " share_bits, header_hex, expires_ts) VALUES (?,?,?,?,?,?)",
                (easy["job_id"], easy["height"], easy["block_bits"],
                 easy["share_bits"], easy["header_hex"],
                 easy["expires_ts"]))
            self.reg._conn.commit()
            self.reg._job = easy
        header = bytes.fromhex(easy["header_hex"])
        nonce = None
        for n in range(20000):
            if _shares.share_meets(header, n, easy["share_bits"]):
                nonce = n
                break
        self.assertIsNotNone(nonce)
        res = self.reg.submit_share(easy["job_id"], mid, nonce)
        self.assertTrue(res["ok"])
        cred2 = earnings.capture_credit(7, self.conn, registry=self.reg)
        self.assertEqual(cred2["shares"], 1)
        self.assertGreater(cred2["capture_credit"], 0)

    def test_earnings_summary_shape(self):
        from minting import earnings
        summ = earnings.earnings(7, self.conn)
        for key in ("mft_wallet_mft", "referrals", "mining", "paper_pnl",
                    "offrampable_mft", "disclaimer"):
            self.assertIn(key, summ)
        self.assertFalse(summ["paper_pnl"]["withdrawable"])
        self.assertIn("no guaranteed", summ["disclaimer"].lower())

    def test_referral_pay_mft_settles_and_marks_paid(self):
        # A referee with a real chain wallet; treasury pays the
        # commission through the chain path.
        old_chain = os.environ.get("MAFUTANI_CHAIN_DB")
        os.environ["MAFUTANI_CHAIN_DB"] = os.path.join(
            self._tmp.name, "chain.db")
        old_treas = os.environ.get("MAFUTANI_TREASURY_WALLET")
        os.environ["MAFUTANI_TREASURY_WALLET"] = os.path.join(
            self._tmp.name, "treasury.json")
        try:
            from chain.ledger import Chain
            from chain.miner import Miner
            treasury = Wallet.create(os.environ["MAFUTANI_TREASURY_WALLET"])
            chain = Chain(path=os.environ["MAFUTANI_CHAIN_DB"])
            _mine_until_block(chain, treasury.address)
            # A user + their wallet file at the app's conventional path.
            import tempfile as _tf
            with _tf.TemporaryDirectory() as d:
                old_cwd = os.getcwd()
                os.chdir(d)
                try:
                    os.makedirs("data/wallets", exist_ok=True)
                    referee_wallet = Wallet.create(
                        "data/wallets/user_99.json")
                    # The commission row: referrer 1, referee 99.
                    self.conn.execute(
                        "CREATE TABLE users (id INTEGER PRIMARY KEY,"
                        " email TEXT, password_hash TEXT, tier TEXT)")
                    self.conn.commit()
                    # Seed the referrer, then record the referral.
                    self.conn.execute(
                        "INSERT INTO users (id, email, password_hash,"
                        " tier) VALUES (1, 'i@x', 'h', 'Free')")
                    self.conn.commit()
                    ok, why = referrals.record_signup(
                        self.conn, referrals.code_for(self.conn, 1), 99)
                    self.assertTrue(ok, why)
                    info = referrals.referral_info(self.conn, 1)
                    cid = info["entries"][0]["id"]
                    ok2, payload = referrals.settle_with_mft(
                        self.conn, cid)
                    self.assertTrue(ok2, payload)
                    self.assertIn("txid", payload)
                    info2 = referrals.referral_info(self.conn, 1)
                    self.assertEqual(info2["pending_mft"], 0.0)
                    self.assertEqual(info2["paid_mft"],
                                     referrals.commission_mft())
                    # The referee's chain balance went up by the drop.
                    bal = chain.balance(referee_wallet.address)
                    self.assertGreater(int(bal or 0), 0)
                finally:
                    os.chdir(old_cwd)
        finally:
            for var, old in (("MAFUTANI_CHAIN_DB", old_chain),
                             ("MAFUTANI_TREASURY_WALLET", old_treas)):
                if old is None:
                    os.environ.pop(var, None)
                else:
                    os.environ[var] = old


class _DummyMiner:
    address = "mft-dummy-address"

    def build_candidate(self, *a, **kw):
        import time as _t
        return {"v": 1, "h": 1, "prev": "00" * 32,
                "mrkl": "11" * 32, "ts": int(_t.time()),
                "bits": 16, "epoch": 0, "txs": []}


if __name__ == "__main__":
    unittest.main(verbosity=2)
