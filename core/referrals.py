"""Referral & commission system. Stdlib only.

Every account can invite new users; the inviter earns an operator-
configured MFT commission when the invited user signs up.

Honest posture (same discipline as the off-ramp/funding flows):
  * the commission is a *ledger entry* in `referral_commissions`
    (status pending -> paid), not an automatic chain mint. An admin (or
    the operator's automated payout policy) settles it through the
    existing wallet/send path with the usual confirmations;
  * one commission per referee (unique on referee_user_id), so invite
    spam cannot multiply payouts;
  * `MAFUTANI_REFERRAL_COMMISSION_MFT` (default 10 MFT) is policy, not
    consensus, and MFT has no guaranteed value;
  * referral codes are random per-user strings (only the code, user id
    and counters are stored; the code is not a secret -- it is displayed
    by its owner -- but it is never disclosed in listings of other
    users).
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import time

DEFAULT_COMMISSION_MFT = 10.0

_SCHEMA = [
    "CREATE TABLE IF NOT EXISTS referrals ("
    " code TEXT PRIMARY KEY, user_id INTEGER NOT NULL UNIQUE,"
    " created_ts INTEGER NOT NULL, uses INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS referral_commissions ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " referrer_id INTEGER NOT NULL, referee_user_id INTEGER NOT NULL"
    " UNIQUE, code TEXT NOT NULL DEFAULT '',"
    " commission_mft REAL NOT NULL, status TEXT NOT NULL DEFAULT"
    " 'pending', created_ts INTEGER NOT NULL, paid_ts INTEGER,"
    " note TEXT NOT NULL DEFAULT '')",
]


def commission_mft():
    try:
        v = float(os.environ.get("MAFUTANI_REFERRAL_COMMISSION_MFT",
                                 str(DEFAULT_COMMISSION_MFT)))
    except Exception:
        v = DEFAULT_COMMISSION_MFT
    return v if v > 0 else DEFAULT_COMMISSION_MFT


def _ensure_tables(conn):
    for stmt in _SCHEMA:
        conn.execute(stmt)
    conn.commit()


def code_for(conn, user_id):
    """The user's referral code; creates one on first use. Any tier."""
    _ensure_tables(conn)
    row = conn.execute("SELECT code FROM referrals WHERE user_id = ?",
                       (int(user_id),)).fetchone()
    if row:
        return str(row["code"]) if hasattr(row, "keys") else str(row[0])
    while True:
        code = "MFT-" + secrets.token_hex(4).upper()
        exists = conn.execute("SELECT 1 FROM referrals WHERE code = ?",
                              (code,)).fetchone()
        if not exists:
            break
    conn.execute("INSERT INTO referrals (code, user_id, created_ts, uses)"
                 " VALUES (?,?,?,0)", (code, int(user_id), int(time.time())))
    conn.commit()
    return code


def record_signup(conn, referrer_code, referee_user_id):
    """Record one commission when `referee_user_id` signs up under
    `referrer_code`. Returns (ok, detail). Idempotent per referee."""
    if not referrer_code or not referee_user_id:
        return False, "no referral"
    _ensure_tables(conn)
    row = conn.execute("SELECT user_id FROM referrals WHERE code = ?",
                       (str(referrer_code).strip().upper(),)).fetchone()
    if row is None:
        return False, "unknown referral code"
    referrer = (row["user_id"] if hasattr(row, "keys") else row[0])
    try:
        referrer = int(referrer)
    except (TypeError, ValueError):
        return False, "unknown referral code"
    if int(referrer) == int(referee_user_id):
        return False, "cannot refer yourself"
    try:
        conn.execute(
            "INSERT INTO referral_commissions (referrer_id,"
            " referee_user_id, code, commission_mft, status, created_ts,"
            " note) VALUES (?,?,?,?,'pending',?,?)",
            (referrer, int(referee_user_id),
             str(referrer_code).strip().upper(), commission_mft(),
             int(time.time()), ""))
        conn.execute("UPDATE referrals SET uses = uses + 1 WHERE code = ?",
                     (str(referrer_code).strip().upper(),))
        conn.commit()
    except sqlite3.IntegrityError:
        return False, "referee already counted"
    return True, "commission recorded"


def referral_info(conn, user_id):
    """The user's code + their pending/paid commissions."""
    _ensure_tables(conn)
    code = code_for(conn, user_id)
    rows = conn.execute(
        "SELECT * FROM referral_commissions WHERE referrer_id = ?"
        " ORDER BY id DESC LIMIT 100", (int(user_id),)).fetchall()
    out = []
    for r in rows:
        out.append({k: r[k] for k in r.keys()} if hasattr(r, "keys")
                   else dict(r))
    pending = sum(c["commission_mft"] for c in out
                  if c["status"] == "pending")
    paid = sum(c["commission_mft"] for c in out
               if c["status"] == "paid")
    return {"code": code, "commission_mft": commission_mft(),
            "pending_mft": round(pending, 4), "paid_mft": round(paid, 4),
            "entries": out,
            "note": ("Referral commissions are operator bookkeeping, "
                     "not an automatic mint and not a value guarantee. "
                     "Settlement follows the existing wallet/send "
                     "controls.")}


def list_commissions(conn, limit=200):
    _ensure_tables(conn)
    rows = conn.execute(
        "SELECT rc.*, r.email AS referrer_email, u.email AS referee_email"
        " FROM referral_commissions rc"
        " JOIN users r ON r.id = rc.referrer_id"
        " JOIN users u ON u.id = rc.referee_user_id"
        " ORDER BY rc.id DESC LIMIT ?", (int(limit),)).fetchall()
    return [{k: row[k] for k in row.keys()} for row in rows]


def settle(conn, commission_id, outcome="paid", note=""):
    """Admin action: mark a commission paid/failed. Bookkeeping only --
    the actual MFT transfer happens through the ordinary wallet path."""
    row = conn.execute(
        "SELECT * FROM referral_commissions WHERE id = ?",
        (int(commission_id),)).fetchone()
    if row is None:
        return None
    status = "paid" if outcome == "paid" else "failed"
    conn.execute(
        "UPDATE referral_commissions SET status = ?, paid_ts = ?,"
        " note = ? WHERE id = ?",
        (status, int(time.time()) if outcome == "paid" else None,
         str(note), int(commission_id)))
    conn.commit()
    return {"id": int(commission_id), "status": status}


def settle_with_mft(conn, commission_id, treasury_wallet=None):
    """Admin action that actually PAYS the commission in MFT: the
    operator's treasury wallet transfers the commission to the
    referee's chain wallet through the ordinary chain path (signed,
    mined in a small block), then the ledger entry is marked paid with
    the txid. Returns (ok, payload). Fails safe: a failed transfer
    leaves the entry pending with the reason recorded."""
    row = conn.execute(
        "SELECT * FROM referral_commissions WHERE id = ?",
        (int(commission_id),)).fetchone()
    if row is None:
        return False, {"error": "unknown commission"}
    d = {k: row[k] for k in row.keys()}
    if d["status"] == "paid":
        return False, {"error": "already paid"}
    referee_wallet = os.path.join(
        "data", "wallets", "user_{}.json".format(int(d["referee_user_id"])))
    if not os.path.isfile(referee_wallet):
        return False, {"error": "referee has no chain wallet yet"}
    treasury = treasury_wallet or os.environ.get(
        "MAFUTANI_TREASURY_WALLET",
        os.path.join("data", "wallets", "treasury.json"))
    treasury = str(treasury)
    if "\x00" in treasury:
        return False, {"error": "invalid treasury wallet path"}
    resolved = os.path.abspath(treasury)
    root = os.path.abspath(os.getcwd())
    try:
        if os.path.commonpath([root, resolved]) != root:
            return False, {"error": "treasury wallet path outside application root"}
    except ValueError:
        return False, {"error": "treasury wallet path outside application root"}
    treasury = resolved
    if not os.path.isfile(treasury):
        return False, {"error": "treasury wallet not configured"}
    try:
        from chain.wallet import Wallet
        from chain.miner import Miner
        from chain.ledger import Chain
        to = Wallet(referee_wallet).load().address
        tw = Wallet(treasury).load()
        c = Chain()
        tx = tw.build_transfer(c, to, float(d["commission_mft"]))
        miner = Miner(c, address=tw.address)
        res = miner.mine_and_submit(extra_txs=[tx], rounds=300000)
        if not res.get("ok"):
            conn.execute(
                "UPDATE referral_commissions SET note = ? WHERE id = ?",
                ("pay failed: {}".format(res.get("reason", ""))[:300],
                 int(commission_id)))
            conn.commit()
            return False, {"error": "MFT transfer failed: {}".format(
                res.get("reason", ""))}
        txid = str(tx.get("txid") or "")
        conn.execute(
            "UPDATE referral_commissions SET status = 'paid', paid_ts = ?,"
            " note = ? WHERE id = ?",
            (int(time.time()), "paid via chain tx {}".format(txid),
             int(commission_id)))
        conn.commit()
        return True, {"txid": txid, "to": to[:16],
                      "amount_mft": d["commission_mft"]}
    except Exception as e:
        return False, {"error": str(e)}
