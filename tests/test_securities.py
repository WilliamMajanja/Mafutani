"""Tests for the securities/ package: double-entry accounting, invoices/
receipts, CDSC workflow, treasury math, skill tiers, document renderers.

All stdlib-only. Each test uses its own in-memory or temp-file database
so the operator's data/ files are never touched.
"""

import datetime
import os
import tempfile
import unittest

from securities import (LedgerEngine, SecuritiesDepository, AccountingError,
                        SecuritiesError, documents, nse, skill, treasury)
from securities.accounting import DEFAULT_CHART
from securities.cdsc import settlement_date, validate_cds_account


class AccountingTests(unittest.TestCase):
    def setUp(self):
        self.eng = LedgerEngine(":memory:")

    def test_chart_seeded(self):
        codes = {a["code"] for a in self.eng.accounts()}
        for code, _name, _cls in DEFAULT_CHART:
            self.assertIn(code, codes)

    def test_unbalanced_journal_refused(self):
        with self.assertRaises(AccountingError):
            self.eng.post([{"account": "1000", "dr": 100}])

    def test_unknown_account_refused(self):
        with self.assertRaises(AccountingError):
            self.eng.post([{"account": "9999", "dr": 1},
                           {"account": "4000", "cr": 1}])

    def test_atomic_post_balancing(self):
        j = self.eng.post([
            {"account": "1000", "dr": 500},
            {"account": "4000", "cr": 500}], ref="T1",
            narration="test", kind="test")
        self.assertEqual(len(j["entries"]), 2)
        self.assertEqual(self.eng.balance("1000"), 500.0)
        self.assertEqual(self.eng.balance("4000"), 500.0)

    def test_trial_balance_balances(self):
        self.eng.post([{"account": "1000", "dr": 100},
                       {"account": "4000", "cr": 60},
                       {"account": "4000", "cr": 40}])
        tb = self.eng.trial_balance()
        self.assertTrue(tb["balanced"])
        self.assertAlmostEqual(tb["total_dr"], 100.0)
        self.assertAlmostEqual(tb["total_cr"], 100.0)

    def test_ledger_running_balance(self):
        self.eng.post([{"account": "1000", "dr": 100},
                       {"account": "4000", "cr": 100}])
        self.eng.post([{"account": "1000", "cr": 30},
                       {"account": "5000", "dr": 30}])
        led = self.eng.ledger("1000")
        self.assertEqual(led["closing_balance"], 70.0)
        self.assertEqual(led["rows"][-1]["balance_after"], 70.0)

    def test_invoice_posts_and_settles(self):
        inv = self.eng.create_invoice("Acme Ltd", [
            {"description": "Commission", "qty": 1, "unit_price": 5000}])
        self.assertEqual(inv["total"], 5000.0)
        self.assertEqual(inv["status"], "open")
        self.assertGreater(self.eng.balance("1101"), 0)
        rcp = self.eng.create_receipt(inv["number"], 3000, method="mpesa")
        self.assertEqual(rcp["method"], "mpesa")
        self.assertEqual(self.eng.invoice(inv["number"])["balance_due"],
                         2000.0)
        self.eng.create_receipt(inv["number"], 2000)
        self.assertEqual(self.eng.invoice(inv["number"])["status"], "paid")

    def test_overpay_refused(self):
        inv = self.eng.create_invoice("A", [
            {"description": "x", "qty": 1, "unit_price": 100}])
        with self.assertRaises(AccountingError):
            self.eng.create_receipt(inv["number"], 101)

    def test_invoice_vat_informational(self):
        inv = self.eng.create_invoice("A", [
            {"description": "x", "qty": 1, "unit_price": 1000}],
            vat_rate=0.16)
        self.assertEqual(inv["vat"], 160.0)
        self.assertEqual(inv["total"], 1160.0)
        # VAT payable is posted as a liability line.
        self.assertAlmostEqual(self.eng.balance("2100"), 160.0)

    def test_document_numbers_are_sequential(self):
        a = self.eng.create_invoice("A", [
            {"description": "x", "qty": 1, "unit_price": 1}])
        b = self.eng.create_invoice("B", [
            {"description": "x", "qty": 1, "unit_price": 1}])
        self.assertNotEqual(a["number"], b["number"])
        self.assertTrue(a["number"].startswith("INV-"))

    def test_profit_and_loss(self):
        self.eng.post([{"account": "1000", "dr": 100},
                       {"account": "4000", "cr": 100}])
        self.eng.post([{"account": "5000", "dr": 25},
                       {"account": "1000", "cr": 25}])
        pl = self.eng.profit_and_loss()
        self.assertEqual(pl["net_profit"], 75.0)

    def test_balance_sheet_balances(self):
        self.eng.post([{"account": "1000", "dr": 100},
                       {"account": "4000", "cr": 100}])
        bs = self.eng.balance_sheet()
        self.assertTrue(bs["balanced"])


class CdscTests(unittest.TestCase):
    def setUp(self):
        self.depo = SecuritiesDepository(":memory:")

    def test_cds_account_validation(self):
        self.assertEqual(validate_cds_account(" 1234-5678 "), "12345678")
        with self.assertRaises(SecuritiesError):
            validate_cds_account("123")
        with self.assertRaises(SecuritiesError):
            validate_cds_account("abcdefgh")

    def test_settlement_dates_skip_weekends(self):
        # Thu 2026-11-26 -> equity T+2 = Mon 2026-11-30
        self.assertEqual(settlement_date("2026-11-26", "equity"),
                         datetime.date(2026, 11, 30))
        # Fri -> Tue
        self.assertEqual(settlement_date("2026-11-27", "equity"),
                         datetime.date(2026, 12, 1))

    def test_settlement_date_holiday_override(self):
        self.assertEqual(
            settlement_date("2026-11-30", "equity",
                            holidays={datetime.date(2026, 12, 1)}),
            datetime.date(2026, 12, 3))

    def test_order_lifecycle_forward_only(self):
        self.depo.add_account("12345678", "Test Investor")
        order = self.depo.place_order("12345678", "SCOM", "buy", 100,
                                      price=12.5)
        self.assertEqual(order["state"], "received")
        self.depo.set_order_state(order["id"], "accepted")
        self.depo.set_order_state(order["id"], "executed")
        # Execution opens a pending settlement row with a future date.
        rows = self.depo.settlements(state="pending")
        self.assertEqual(len(rows), 1)
        self.assertGreater(
            datetime.date.fromisoformat(rows[0]["settlement_date"]),
            datetime.date.today())
        with self.assertRaises(SecuritiesError):
            # Cannot move backwards.
            self.depo.set_order_state(order["id"], "accepted")

    def test_cannot_settle_before_settlement_date(self):
        self.depo.add_account("12345678", "Test Investor")
        order = self.depo.place_order("12345678", "SCOM", "buy", 100,
                                      price=10.0)
        self.depo.set_order_state(order["id"], "executed")
        rows = self.depo.settlements(state="pending")
        with self.assertRaises(SecuritiesError):
            self.depo.settle(rows[0]["id"], outcome="settled")
        # Failure to settle is always recordable.
        self.depo.settle(rows[0]["id"], outcome="failed", notes="test")
        self.assertEqual(
            self.depo.settlements(limit=1, state="failed")[0]["state"],
            "failed")

    def test_unknown_account_refused(self):
        with self.assertRaises(SecuritiesError):
            self.depo.place_order("00000000", "SCOM", "buy", 1)

    def test_corporate_actions(self):
        ca = self.depo.add_corporate_action(
            "SCOM", "dividend", "2026-12-01", "2026-12-02", amount=0.65)
        self.assertEqual(ca["kind"], "dividend")
        self.assertEqual(
            self.depo.corporate_actions(symbol="SCOM")[0]["amount"], 0.65)

    def test_status_disclaimers_travel(self):
        st = self.depo.status()
        self.assertIn("disclaimer", st)
        self.assertIn("CMA", st["disclaimer"])


class TreasuryTests(unittest.TestCase):
    def test_tbill_true_yield(self):
        # 10% on 91 days: price = 100 / (1 + 0.1 * 91/365)
        px = treasury.tbill_price(0.10, 91, basis="true_yield")
        self.assertAlmostEqual(px, 100 / (1 + 0.1 * 91 / 365), places=6)
        self.assertAlmostEqual(
            treasury.tbill_yield(px, 91, basis="true_yield"), 0.10,
            places=6)

    def test_tbill_discount_basis_differs(self):
        px_true = treasury.tbill_price(0.10, 91, basis="true_yield")
        px_disc = treasury.tbill_price(0.10, 91, basis="discount")
        self.assertNotAlmostEqual(px_true, px_disc, places=4)

    def test_tbill_guardrails(self):
        with self.assertRaises(treasury.TreasuryError):
            treasury.tbill_price(0.10, 0)
        with self.assertRaises(treasury.TreasuryError):
            treasury.tbill_price(5.0, 91)
        with self.assertRaises(treasury.TreasuryError):
            treasury.tbill_price(0.1, 91, basis="magic")

    def test_bond_price_par_coupon(self):
        # A bond at par yields the coupon: price ~100 when r == c.
        px = treasury.bond_price(0.10, 0.10, 5)
        self.assertAlmostEqual(px, 100.0, places=6)

    def test_bond_ytm_roundtrip(self):
        ytm = treasury.bond_yield(95.0, 0.08, 5)
        px = treasury.bond_price(ytm, 0.08, 5)
        self.assertAlmostEqual(px, 95.0, places=4)

    def test_accrued_interest(self):
        ai = treasury.accrued_interest(0.10, 30, days_in_period=182)
        self.assertAlmostEqual(ai, 0.10 * 100 * 30 / 182, places=6)

    def test_auction_clears_cheapest_first(self):
        auc = treasury.TbillAuction(91, offered_amount=10_000_000)
        auc.add_bid("A", 6_000_000, yield_rate=0.095)
        auc.add_bid("B", 6_000_000, yield_rate=0.100)
        result = auc.clear()
        self.assertIsNotNone(result["cut_off_yield"])
        # The cut-off yield is the yield of the bid that covers the
        # offered amount (B at 10%); A is fully allotted first.
        self.assertEqual(result["cut_off_yield"], 0.100)
        allot = {a["bidder"]: a["amount"] for a in result["allotments"]}
        self.assertEqual(allot["A"], 6_000_000)
        self.assertEqual(allot["B"], 4_000_000)

    def test_auction_non_competitive_cap(self):
        auc = treasury.TbillAuction(91, offered_amount=1_000_000)
        auc.add_bid("C", 400_000, competitive=False)
        auc.add_bid("A", 1_000_000, yield_rate=0.10)
        result = auc.clear()
        nc = [a for a in result["allotments"]
              if a.get("non_competitive")]
        self.assertLessEqual(sum(a["amount"] for a in nc), 300_000)


class SkillTests(unittest.TestCase):
    def test_level_ladder(self):
        self.assertTrue(skill.allowed(1, "invoice"))
        self.assertFalse(skill.allowed(1, "trial_balance"))
        self.assertTrue(skill.allowed(3, "trial_balance"))
        self.assertTrue(skill.allowed(5, "audit_trail"))
        self.assertFalse(skill.allowed(4, "audit_trail"))

    def test_level_by_number_or_name(self):
        self.assertEqual(skill.level_index("cpa_advanced"), 4)
        self.assertEqual(skill.level_index("5"), 4)
        self.assertEqual(skill.level_index("garbage"), 0)

    def test_describe_lists_levels(self):
        rows = skill.describe()
        self.assertEqual(len(rows), 6)  # 5 levels + note


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.eng = LedgerEngine(":memory:")

    def test_invoice_render_text_and_html(self):
        inv = self.eng.create_invoice("Acme Ltd", [
            {"description": "Brokerage commission", "qty": 2,
             "unit_price": 1500}])
        text = documents.render_invoice(inv, fmt="text")
        self.assertIn("INVOICE", text)
        self.assertIn("Acme Ltd", text)
        self.assertIn("3,000.00", text)
        html = documents.render_invoice(inv, fmt="html")
        self.assertIn("Invoice", html)
        self.assertIn("Acme Ltd", html)

    def test_receipt_render(self):
        inv = self.eng.create_invoice("A", [
            {"description": "x", "qty": 1, "unit_price": 500}])
        rcp = self.eng.create_receipt(inv["number"], 500)
        text = documents.render_receipt(rcp, fmt="text")
        self.assertIn("RECEIPT", text)
        self.assertIn(inv["number"], text)

    def test_disclaimer_travels(self):
        inv = self.eng.create_invoice("A", [
            {"description": "x", "qty": 1, "unit_price": 1}])
        self.assertIn("not a tax invoice",
                      documents.render_invoice(inv, fmt="text"))


class NseTests(unittest.TestCase):
    def test_catalogue_has_classes(self):
        self.assertEqual(nse.lookup("SCOM")["class"], "equity")
        self.assertEqual(nse.lookup("SCOM")["board_lot"], 100)
        self.assertIsNone(nse.lookup("NOTREAL"))
        self.assertIn("equity", [c["class"] for c in nse.catalogue()])


if __name__ == "__main__":
    unittest.main(verbosity=2)
