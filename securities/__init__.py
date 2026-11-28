"""Mafutani securities & accounting layer (Kenyan capital markets).

Modules:
  cdsc        CDSC-style settlement & custody workflow model (T+2, CDS
              accounts, order lifecycle, corporate actions)
  nse         NSE reference catalogue (data, not a live feed)
  treasury    T-bill (91/182/364) and Treasury bond pricing math
  accounting  double-entry ledger + invoices/receipts/statements
  skill       beginner-to-CPA view tiers (1..5)
  documents   printable invoice/receipt/statement renderers

This entire package is *workflow plumbing*, in the same posture the repo
already takes for Daraja/M-Pesa and KYC: it models the paperwork and the
math of Kenyan securities broking, and is NOT a CMA brokerage license,
NOT a live CDSC integration, NOT tax/IFRS/regulatory advice, and NOT
exchange-confirmed market data. Live broking in Kenya requires licensing
by the Capital Markets Authority and a licensed back-office channel;
operators own that process end to end.
"""

from .accounting import AccountingError, LedgerEngine, get_engine  # noqa: F401
from .cdsc import (SecuritiesDepository, SecuritiesError,  # noqa: F401
                   settlement_date, validate_cds_account, get_depository)
from .treasury import (TbillAuction, TreasuryError, accrued_interest,  # noqa: F401
                       bond_price, bond_yield, tbill_price, tbill_yield)
from . import skill, nse, documents  # noqa: F401

__all__ = [
    "LedgerEngine", "get_engine", "AccountingError",
    "SecuritiesDepository", "get_depository", "SecuritiesError",
    "settlement_date", "validate_cds_account",
    "TbillAuction", "TreasuryError", "tbill_price", "tbill_yield",
    "bond_price", "bond_yield", "accrued_interest",
    "skill", "nse", "documents",
]
