"""Tests for the referral & MFT-commission system (core/referrals.py).

Every tier can invite; the inviter earns an operator-configured MFT
commission recorded as a ledger entry on the referee's signup. One
commission per referee; self-referral refused; settlement is admin
bookkeeping (the MFT transfer itself follows the ordinary wallet path).
"""

import os
import sqlite3
import tempfile
import unittest

from core import referrals


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " email TEXT UNIQUE, password_hash TEXT, tier TEXT)")
    referrals._ensure_tables(conn)
    return conn


def _user(conn, email):
    cur = conn.execute(
        "INSERT INTO users (email, password_hash, tier) VALUES (?,?,?)",
        (email, "x", "Free"))
    conn.commit()
    return cur.lastrowid


class ReferralTests(unittest.TestCase):
    def setUp(self):
        self.conn = _db()

    def tearDown(self):
        self.conn.close()

    def test_any_tier_gets_a_code(self):
        uid = _user(self.conn, "free@example.com")
        code = referrals.code_for(self.conn, uid)
        self.assertTrue(code.startswith("MFT-"))
        # Stable across calls.
        self.assertEqual(referrals.code_for(self.conn, uid), code)

    def test_signup_records_one_commission(self):
        inviter = _user(self.conn, "inviter@example.com")
        code = referrals.code_for(self.conn, inviter)
        referee = _user(self.conn, "referee@example.com")
        ok, why = referrals.record_signup(self.conn, code, referee)
        self.assertTrue(ok, why)
        info = referrals.referral_info(self.conn, inviter)
        self.assertEqual(len(info["entries"]), 1)
        self.assertEqual(info["entries"][0]["status"], "pending")
        self.assertEqual(info["pending_mft"], referrals.commission_mft())
        # A second signup under the same code is a new referee: allowed.
        referee2 = _user(self.conn, "referee2@example.com")
        ok, _ = referrals.record_signup(self.conn, code, referee2)
        self.assertTrue(ok)

    def test_same_referee_cannot_double_count(self):
        inviter = _user(self.conn, "i@example.com")
        code = referrals.code_for(self.conn, inviter)
        referee = _user(self.conn, "r@example.com")
        self.assertTrue(referrals.record_signup(self.conn, code,
                                                referee)[0])
        ok, why = referrals.record_signup(self.conn, code, referee)
        self.assertFalse(ok)
        self.assertIn("already counted", why)

    def test_self_referral_refused(self):
        uid = _user(self.conn, "self@example.com")
        code = referrals.code_for(self.conn, uid)
        ok, why = referrals.record_signup(self.conn, code, uid)
        self.assertFalse(ok)
        self.assertIn("yourself", why)

    def test_unknown_code_refused(self):
        referee = _user(self.conn, "r@example.com")
        ok, why = referrals.record_signup(self.conn, "MFT-DEADBEEF",
                                          referee)
        self.assertFalse(ok)

    def test_settle_marks_paid(self):
        inviter = _user(self.conn, "i@example.com")
        code = referrals.code_for(self.conn, inviter)
        referee = _user(self.conn, "r@example.com")
        referrals.record_signup(self.conn, code, referee)
        info = referrals.referral_info(self.conn, inviter)
        cid = info["entries"][0]["id"]
        row = referrals.settle(self.conn, cid, outcome="paid")
        self.assertEqual(row["status"], "paid")
        info2 = referrals.referral_info(self.conn, inviter)
        self.assertEqual(info2["paid_mft"], referrals.commission_mft())
        self.assertEqual(info2["pending_mft"], 0.0)

    def test_commission_amount_env_configurable(self):
        old = os.environ.get("MAFUTANI_REFERRAL_COMMISSION_MFT")
        os.environ["MAFUTANI_REFERRAL_COMMISSION_MFT"] = "25"
        try:
            self.assertEqual(referrals.commission_mft(), 25.0)
        finally:
            if old is None:
                os.environ.pop("MAFUTANI_REFERRAL_COMMISSION_MFT", None)
            else:
                os.environ["MAFUTANI_REFERRAL_COMMISSION_MFT"] = old

    def test_admin_listing_joins_emails(self):
        inviter = _user(self.conn, "i@example.com")
        code = referrals.code_for(self.conn, inviter)
        referee = _user(self.conn, "r@example.com")
        referrals.record_signup(self.conn, code, referee)
        rows = referrals.list_commissions(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["referrer_email"], "i@example.com")
        self.assertEqual(rows[0]["referee_email"], "r@example.com")


if __name__ == "__main__":
    unittest.main(verbosity=2)
