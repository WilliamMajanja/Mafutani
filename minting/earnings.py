"""Mafutani earnings: one view over everything a user can off-ramp.

Unifies the three earning ledgers behind one summary so the Daraja
off-ramp ("both MFT and Mafutani earnings") has a single, honest input:

  * MFT wallet balance      -- the chain wallet (off-rampable today via
                               the existing /api/offramp/mpesa flow)
  * referral commissions    -- pending/paid MFT from core/referrals.py
                               (operator settles by paying MFT to the
                               user's wallet; see settle(..., pay=True))
  * mining capture credit   -- the user's devices' verified shares
                               (cluster members linked to accounts at
                               enroll time; credit is ATTRIBUTION, not
                               spendable MFT -- it becomes MFT when the
                               operator pays it out)
  * paper trading P&L       -- view-only: simulation, never withdrawable
                               and never converted into MFT implicitly

Nothing here promises value, liquidity or settlement: MFT is
experimental/unaudited, capture credit is off-chain bookkeeping, and
Daraja acceptance is not settlement.
"""

from __future__ import annotations

import os


def _num(v, default=0.0):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return default


def mft_balance(user_id, conn=None):
    """The user's chain-wallet balance in MFT (0.0 when no wallet)."""
    try:
        from chain.wallet import Wallet
        from chain.ledger import Chain
        path = os.path.join("data", "wallets",
                            "user_{}.json".format(int(user_id)))
        if not os.path.isfile(path):
            return 0.0
        w = Wallet(path).load()
        c = Chain()
        bal = c.balance_of(w.address)
        return float(bal or 0) / 1e8 if isinstance(bal, (int, float,
                                                         str)) else 0.0
    except Exception:
        return 0.0


def referral_commissions(user_id, conn):
    try:
        from core.referrals import referral_info
        info = referral_info(conn, int(user_id))
        return {"pending_mft": info.get("pending_mft", 0.0),
                "paid_mft": info.get("paid_mft", 0.0)}
    except Exception:
        return {"pending_mft": 0.0, "paid_mft": 0.0}


def capture_credit(user_id, conn=None, registry=None):
    """Verified-share capture credit for the user's linked devices."""
    try:
        from node.cluster import get_registry
        reg = registry or get_registry()
        member_ids = reg.member_ids_for_user(int(user_id))
        credit = reg.credit()
        total = 0.0
        shares = 0
        for m in credit.get("members") or []:
            if m.get("member_id") in member_ids:
                total += _num(m.get("credit"))
                shares += int(m.get("n") or 0)
        return {"capture_credit": round(total, 4), "shares": shares}
    except Exception:
        return {"capture_credit": 0.0, "shares": 0}


def paper_pnl(user_id, conn):
    """View-only simulated P&L; never withdrawable."""
    try:
        row = conn.execute(
            "SELECT COALESCE(SUM(realized_pnl),0) AS pnl FROM fills WHERE"
            " user_id = ?", (int(user_id),)).fetchone()
        return _num(row["pnl"] if row is not None else 0)
    except Exception:
        return 0.0


def earnings(user_id, conn):
    """The unified earnings summary a user sees before off-ramping."""
    return {
        "mft_wallet_mft": mft_balance(user_id, conn),
        "referrals": referral_commissions(user_id, conn),
        "mining": capture_credit(user_id, conn),
        "paper_pnl": {
            "amount": round(paper_pnl(user_id, conn), 4),
            "withdrawable": False,
            "note": "Paper trading P&L is simulation; it is never "
                    "converted to MFT or off-ramped implicitly.",
        },
        "offrampable_mft": round(
            mft_balance(user_id, conn) +
            referral_commissions(user_id, conn)["pending_mft"], 4),
        "disclaimer": ("MFT is experimental/unaudited with no guaranteed "
                       "value, price, liquidity or settlement. Capture "
                       "credit is attribution, not spendable MFT, until "
                       "the operator pays it out. Daraja acceptance is "
                       "not settlement."),
    }
