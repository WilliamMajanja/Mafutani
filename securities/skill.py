"""Skill tiers for the securities/accounting surface. Stdlib only.

The same engine serves a beginner keeping a simple invoice book and a
qualified accountant closing a trial balance. The tier is a *view gate*,
not a permission gate: the engine computes everything regardless, and
the tier decides which tools the UI/terminal exposes.

Levels (mirroring the Kenyan CPA progression colloquially, not the
official KASNEB syllabus -- this is a product ladder, not a
certification):

  1  Beginner        invoices, receipts, simple balances, statements
  2  Bookkeeper      + journals, customer/debtor ledger, aged invoices
  3  Accountant      + trial balance, full ledger drill-down
  4  CPA Intermediate + profit & loss, balance sheet, VAT (informational)
  5  CPA Advanced    + audit trail, settlement recon, corporate actions,
                        treasury pricing, multi-currency views
"""

SKILL_LEVELS = ("beginner", "bookkeeper", "accountant", "cpa_intermediate",
                "cpa_advanced")

#: feature -> minimum level (index into SKILL_LEVELS)
FEATURES = {
    "invoice": 0,
    "receipt": 0,
    "statement": 0,
    "balances": 0,
    "journal": 1,
    "debtors_ledger": 1,
    "aged_invoices": 1,
    "trial_balance": 2,
    "ledger": 2,
    "profit_and_loss": 3,
    "balance_sheet": 3,
    "vat_informational": 3,
    "audit_trail": 4,
    "settlement_recon": 4,
    "corporate_actions": 4,
    "treasury_pricing": 4,
    "multi_currency": 4,
}


def level_index(name):
    name = str(name or "").strip().lower()
    if name.isdigit():
        i = int(name) - 1
        return max(0, min(len(SKILL_LEVELS) - 1, i))
    try:
        return SKILL_LEVELS.index(name)
    except ValueError:
        return 0


def allowed(level, feature):
    return level_index(level) >= FEATURES.get(feature, len(SKILL_LEVELS))


def describe(level=None):
    """What a level (or all levels) can see. The engine's honest framing
    travels with it: nothing here is tax/IFRS/regulatory advice."""
    out = []
    for i, name in enumerate(SKILL_LEVELS):
        if level is not None and name != str(level).strip().lower() and \
                not (str(level).strip().isdigit() and
                     int(level) - 1 == i):
            continue
        features = sorted(f for f, min_lvl in FEATURES.items()
                          if min_lvl <= i)
        out.append({"level": i + 1, "name": name,
                    "features": features})
    out.append({"note": "Skill tiers are a product ladder, not a KASNEB "
                        "certification, and not tax/accounting/regulatory "
                        "advice."})
    return out
