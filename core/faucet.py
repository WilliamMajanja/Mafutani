"""CommCoin/MFT faucet. Stdlib only.

A small, operator-funded faucet so newcomers can hold their first MFT:
claim -> the faucet wallet signs a transfer to your address and mines it
in a small block (same path as /api/chain/send, same confirmation and
audit discipline).

Honesty, encoded in every surface:

  * MFT is experimental/unaudited and has NO guaranteed value. The
    faucet dispenses network access, not wealth -- the repo's standard
    language travels in every response.
  * Anti-abuse by construction: per-address cooldown, per-IP daily cap,
    a global daily cap, address-shape validation, and the faucet runs
    from a DEDICATED operator wallet (never a user wallet; the stateful
    PQC wallet index is protected by the wallet's own capacity checks).
  * The faucet is OFF unless the operator creates a faucet wallet and
    enables it (MAFUTANI_FAUCET_ENABLED=1); an unconfigured faucet is
    indistinguishable from a missing route.
"""

from __future__ import annotations

import os
import sqlite3
import time

#: Default faucet wallet location (resolved at call time -- the operator
#: may set MAFUTANI_FAUCET_WALLET after import, e.g. in tests/deploys).
FAUCET_WALLET = os.path.join("data", "wallets", "faucet.json")


def faucet_wallet_path():
    return os.environ.get("MAFUTANI_FAUCET_WALLET", FAUCET_WALLET)
DEFAULT_AMOUNT_MFT = 100.0
DEFAULT_COOLDOWN_S = 86400
DEFAULT_MAX_PER_IP_DAY = 5
DEFAULT_MAX_GLOBAL_DAY = 500

_SCHEMA = [
    "CREATE TABLE IF NOT EXISTS faucet_claims ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " address TEXT NOT NULL, ip TEXT NOT NULL DEFAULT '',"
    " amount_mft REAL NOT NULL, txid TEXT NOT NULL DEFAULT '',"
    " status TEXT NOT NULL DEFAULT 'pending',"
    " ts INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '')",
    "CREATE INDEX IF NOT EXISTS idx_faucet_addr_ts"
    " ON faucet_claims (address, ts)",
]


def _env_float(name, default):
    try:
        return float(os.environ.get(name, str(default)))
    except Exception:
        return default


def enabled():
    return os.environ.get("MAFUTANI_FAUCET_ENABLED", "0") == "1"


def amount_mft():
    return max(0.0, _env_float("MAFUTANI_FAUCET_AMOUNT_MFT",
                               DEFAULT_AMOUNT_MFT))


def cooldown_s():
    return max(60, int(_env_float("MAFUTANI_FAUCET_COOLDOWN_S",
                                  DEFAULT_COOLDOWN_S)))


def max_per_ip_day():
    return max(0, int(_env_float("MAFUTANI_FAUCET_MAX_PER_IP_DAY",
                                 DEFAULT_MAX_PER_IP_DAY)))


def max_global_day():
    return max(0, int(_env_float("MAFUTANI_FAUCET_MAX_GLOBAL_DAY",
                                 DEFAULT_MAX_GLOBAL_DAY)))


def _ensure_tables(conn):
    for stmt in _SCHEMA:
        conn.execute(stmt)
    conn.commit()


def status(conn, address=None, ip=""):
    """Faucet status for one (address, ip): amount, cooldown, caps and
    the honest disclaimer. Never raises."""
    if not enabled():
        return {"enabled": False, "note": "faucet is not enabled"}
    _ensure_tables(conn)
    now = int(time.time())
    out = {
        "enabled": True,
        "amount_mft": amount_mft(),
        "cooldown_s": cooldown_s(),
        "max_per_ip_day": max_per_ip_day(),
        "max_global_day": max_global_day(),
        "disclaimer": ("CommCoin/MFT is experimental/unaudited and has "
                       "no guaranteed value, price, liquidity or "
                       "settlement. Faucet drops are network access, "
                       "not a gift of value, and transfers may be "
                       "irreversible."),
    }
    if address:
        row = conn.execute(
            "SELECT ts, txid, status FROM faucet_claims WHERE address = ?"
            " ORDER BY id DESC LIMIT 1", (str(address),)).fetchone()
        if row is not None:
            age = now - int(row["ts"])
            out["last_claim_s"] = age
            out["can_claim"] = age >= cooldown_s()
            out["last_txid"] = row["txid"]
        else:
            out["last_claim_s"] = None
            out["can_claim"] = True
    if ip:
        day = now - 86400
        row = conn.execute(
            "SELECT COUNT(*) FROM faucet_claims WHERE ip = ? AND ts > ?",
            (str(ip), day)).fetchone()
        out["ip_claims_today"] = int(row[0])
    row = conn.execute(
        "SELECT COUNT(*) FROM faucet_claims WHERE ts > ?",
        (now - 86400,)).fetchone()
    out["global_claims_today"] = int(row[0])
    return out


def _valid_address(address):
    """Shape-check: mft1 + 40 hex chars (the chain's own validation
    still applies at build_transfer time)."""
    a = str(address or "").strip().lower()
    return a.startswith("mft1") and len(a) == 44 and \
        all(c in "0123456789abcdef" for c in a[4:])


def claim(conn, address, ip=""):
    """Attempt one faucet drop. Returns (ok, payload). Never raises.

    The drop runs through the ordinary wallet/chain path: build_transfer
    + mine in a small block, exactly like /api/chain/send. The faucet's
    dedicated wallet is stateful (PQC index) -- the wallet's own
    capacity/save fail-safes apply, and the faucet refuses to operate if
    the wallet cannot persist its state.
    """
    _ensure_tables(conn)
    if not enabled():
        return False, {"error": "faucet is not enabled"}
    if not _valid_address(address):
        return False, {"error": "invalid MFT address (mft1 + 40 hex)"}
    now = int(time.time())
    st = status(conn, address=address, ip=ip)
    if not st.get("can_claim", True):
        return False, {"error": "cooldown active; retry in {}s".format(
            max(0, st.get("cooldown_s", 0) - st.get("last_claim_s", 0)))}
    if max_per_ip_day() and st.get("ip_claims_today", 0) >= \
            max_per_ip_day():
        return False, {"error": "daily per-IP cap reached"}
    if max_global_day() and st.get("global_claims_today", 0) >= \
            max_global_day():
        return False, {"error": "daily faucet cap reached"}
    if not os.path.isfile(faucet_wallet_path()):
        return False, {"error": "faucet wallet is not configured"}
    amt = amount_mft()
    if amt <= 0:
        return False, {"error": "faucet amount is zero"}
    try:
        from chain.wallet import Wallet
        from chain.miner import Miner
        w = Wallet(faucet_wallet_path()).load()
        from chain.ledger import Chain
        c = Chain()
        tx = w.build_transfer(c, address, amt)
        miner = Miner(c, address=w.address)
        res = miner.mine_and_submit(extra_txs=[tx], rounds=300000)
    except Exception as e:
        return False, {"error": "faucet chain error: {}".format(e)}
    txid = str(tx.get("txid") or "")
    status_str = "paid" if res.get("ok") else "failed"
    note = "" if res.get("ok") else str(res.get("reason", ""))[:200]
    conn.execute(
        "INSERT INTO faucet_claims (address, ip, amount_mft, txid,"
        " status, ts, note) VALUES (?,?,?,?,?,?,?)",
        (address.lower(), str(ip or ""), amt, txid, status_str, now, note))
    conn.commit()
    if not res.get("ok"):
        return False, {"error": "faucet tx failed: {}".format(note)}
    return True, {
        "address": address.lower(),
        "amount_mft": amt,
        "txid": txid,
        "disclaimer": status(conn)["disclaimer"],
    }


def claims(conn, limit=100):
    _ensure_tables(conn)
    rows = conn.execute(
        "SELECT * FROM faucet_claims ORDER BY id DESC LIMIT ?",
        (int(limit),)).fetchall()
    return [{k: r[k] for k in r.keys()} for r in rows]
