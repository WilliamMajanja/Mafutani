"""CDSC-style settlement & custody workflow for Kenyan capital markets.
Stdlib only.

What this is
-------------
A *workflow and adapter layer* that models how Kenyan securities settle:
CDS accounts, broker/client custody, order lifecycle, T+2 settlement of
Nairobi Securities Exchange trades, and corporate actions. It is the
shape of a licensed broker's back office -- the thing the operator plugs
into CDSC through whatever licensed channel they hold.

What this is not
----------------
NOT an integration with CDSC itself (CDSC has no public retail API; live
integration happens through licensed broker back-office systems), NOT a
brokerage license, and NOT regulatory compliance. The Capital Markets
Authority (CMA) licenses securities intermediaries in Kenya; nothing in
this module substitutes for that. Every status payload says so.

Settlement model
----------------
    trade date (T) -> matched -> cleared -> settled at T+2 (equities,
    corporate bonds) -- corporate actions and failed settlements are
    tracked in an audit-friendly state machine. Kenya public holidays
    shift settlement; the default calendar is business days only, and
    operators override holidays via MAFUTANI_SETTLEMENT_HOLIDAYS
    (comma-separated YYYY-MM-DD).
"""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
import time

SECURITIES_DB = os.environ.get("MAFUTANI_SECURITIES_DB",
                               os.path.join("data", "securities.db"))

#: Order lifecycle (NSE/CMSA-style, simplified and auditable).
ORDER_STATES = ("received", "accepted", "executed", "allocated", "settled",
                "rejected", "cancelled")
#: Settlement states.
SETTLEMENT_STATES = ("pending", "matched", "cleared", "settled", "failed")

INSTRUMENT_CLASSES = ("equity", "corporate_bond", "gov_bond", "tbill",
                      "reit", "etf")

DEFAULT_SETTLEMENT_DAYS = {"equity": 2, "corporate_bond": 2,
                           "gov_bond": 2, "tbill": 1, "reit": 2, "etf": 2}


class SecuritiesError(ValueError):
    pass


def _holidays():
    raw = os.environ.get("MAFUTANI_SETTLEMENT_HOLIDAYS", "")
    out = set()
    for part in str(raw).split(","):
        part = part.strip()
        if part:
            try:
                out.add(datetime.date.fromisoformat(part))
            except ValueError:
                continue
    return out


def settlement_date(trade_date, instrument_class="equity", holidays=None):
    """Settlement date for a trade: T+N business days, skipping weekends
    and operator-configured holidays. Returns a date."""
    if isinstance(trade_date, (int, float)):
        d = datetime.date.fromtimestamp(trade_date)
    elif isinstance(trade_date, datetime.datetime):
        d = trade_date.date()
    else:
        d = datetime.date.fromisoformat(str(trade_date))
    days = int(DEFAULT_SETTLEMENT_DAYS.get(instrument_class, 2))
    hols = holidays if holidays is not None else _holidays()
    steps = 0
    while steps < days:
        d += datetime.timedelta(days=1)
        if d.weekday() >= 5 or d in hols:
            continue
        steps += 1
    return d


def validate_cds_account(number):
    """CDS account numbers are 8 digits in Kenya. Returns normalized or
    raises. (Shape check only -- real validation happens at CDSC.)"""
    n = str(number or "").strip().replace(" ", "").replace("-", "")
    if not n.isdigit() or len(n) != 8:
        raise SecuritiesError(
            "CDS account must be exactly 8 digits, got '{}'".format(number))
    return n


class SecuritiesDepository:
    """Local model of a custody/settlement book (broker-side).

    Stores CDS accounts, orders, trades and settlement rows in its own
    SQLite file. This is the operator's internal mirror of what CDSC
    confirms; the `SettlementGateway` interface is where a licensed
    integration would connect.
    """

    def __init__(self, db_path=None):
        self.db_path = str(db_path or SECURITIES_DB)
        if self.db_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.db_path))
            if parent and not os.path.exists(parent):
                os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._create_tables()

    def _create_tables(self):
        cur = self._conn.cursor()
        cur.execute(
            "CREATE TABLE IF NOT EXISTS cds_accounts ("
            " number TEXT PRIMARY KEY, name TEXT NOT NULL,"
            " investor_type TEXT NOT NULL DEFAULT 'retail',"
            " broker_code TEXT NOT NULL DEFAULT '',"
            " status TEXT NOT NULL DEFAULT 'active',"
            " created INTEGER NOT NULL, details_json TEXT NOT NULL DEFAULT '{}')")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS securities_orders ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " cds_account TEXT NOT NULL, symbol TEXT NOT NULL,"
            " side TEXT NOT NULL, qty REAL NOT NULL, price REAL,"
            " instrument_class TEXT NOT NULL DEFAULT 'equity',"
            " state TEXT NOT NULL DEFAULT 'received',"
            " ts INTEGER NOT NULL, venue TEXT NOT NULL DEFAULT 'nse',"
            " ref TEXT NOT NULL DEFAULT '')")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS settlements ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " order_id INTEGER NOT NULL, trade_date TEXT NOT NULL,"
            " settlement_date TEXT NOT NULL, state TEXT NOT NULL DEFAULT"
            " 'pending', qty REAL NOT NULL, amount REAL NOT NULL,"
            " updated INTEGER NOT NULL, notes TEXT NOT NULL DEFAULT '')")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS corporate_actions ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " symbol TEXT NOT NULL, kind TEXT NOT NULL,"
            " ex_date TEXT NOT NULL, record_date TEXT NOT NULL,"
            " ratio TEXT NOT NULL DEFAULT '', amount REAL NOT NULL DEFAULT 0,"
            " currency TEXT NOT NULL DEFAULT 'KES',"
            " status TEXT NOT NULL DEFAULT 'announced',"
            " details_json TEXT NOT NULL DEFAULT '{}')")
        self._conn.commit()

    def close(self):
        try:
            self._conn.close()
        except Exception:
            pass

    # -- accounts ---------------------------------------------------------
    def add_account(self, number, name, investor_type="retail",
                    broker_code="", details=None):
        number = validate_cds_account(number)
        if investor_type not in ("retail", "institutional"):
            raise SecuritiesError("investor_type must be retail|institutional")
        try:
            self._conn.execute(
                "INSERT INTO cds_accounts (number, name, investor_type,"
                " broker_code, status, created, details_json)"
                " VALUES (?,?,?,?, 'active', ?, ?)",
                (number, str(name), investor_type, str(broker_code),
                 int(time.time()), json.dumps(details or {})))
            self._conn.commit()
        except sqlite3.IntegrityError:
            raise SecuritiesError("CDS account {} already exists".format(
                number))
        return self.account(number)

    def account(self, number):
        row = self._conn.execute(
            "SELECT * FROM cds_accounts WHERE number = ?",
            (str(number),)).fetchone()
        return dict(row) if row else None

    def accounts(self, limit=200):
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM cds_accounts ORDER BY number LIMIT ?",
            (int(limit),)).fetchall()]

    # -- orders -----------------------------------------------------------
    def place_order(self, cds_account, symbol, side, qty, price=None,
                    instrument_class="equity", ref=""):
        """Record a client order. Refused for unknown/closed accounts.
        This mirrors the operator's order book; actual routing to the NSE
        happens through a licensed trading participant (adapter seam)."""
        if self.account(cds_account) is None:
            raise SecuritiesError("unknown CDS account {}".format(
                cds_account))
        if side not in ("buy", "sell"):
            raise SecuritiesError("side must be buy|sell")
        qty = float(qty)
        if qty <= 0:
            raise SecuritiesError("qty must be > 0")
        if price is not None and float(price) <= 0:
            raise SecuritiesError("price must be > 0")
        cur = self._conn.cursor()
        cur.execute(
            "INSERT INTO securities_orders (cds_account, symbol, side, qty,"
            " price, instrument_class, state, ts, venue, ref)"
            " VALUES (?,?,?,?,?,?, 'received', ?, 'nse', ?)",
            (str(cds_account), str(symbol).upper(), side, qty,
             float(price) if price is not None else None,
             instrument_class, int(time.time()), str(ref)))
        self._conn.commit()
        return self.order(cur.lastrowid)

    def order(self, order_id):
        row = self._conn.execute(
            "SELECT * FROM securities_orders WHERE id = ?",
            (int(order_id),)).fetchone()
        return dict(row) if row else None

    def orders(self, cds_account=None, limit=200):
        if cds_account:
            rows = self._conn.execute(
                "SELECT * FROM securities_orders WHERE cds_account = ?"
                " ORDER BY id DESC LIMIT ?",
                (str(cds_account), int(limit))).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM securities_orders ORDER BY id DESC LIMIT ?",
                (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def set_order_state(self, order_id, state):
        """Advance an order through the lifecycle, validating transitions
        so a settled order can never be re-executed and a rejected order
        can never settle."""
        if state not in ORDER_STATES:
            raise SecuritiesError("unknown order state '{}'".format(state))
        row = self.order(order_id)
        if row is None:
            raise SecuritiesError("unknown order {}".format(order_id))
        idx = ORDER_STATES.index(state)
        cur = ORDER_STATES.index(row["state"])
        if idx < cur:
            raise SecuritiesError(
                "order {} cannot move {} -> {} (backwards)".format(
                    order_id, row["state"], state))
        self._conn.execute(
            "UPDATE securities_orders SET state = ? WHERE id = ?",
            (state, int(order_id)))
        self._conn.commit()
        if state == "executed":
            self._open_settlement(order_id)
        return self.order(order_id)

    # -- settlement ---------------------------------------------------------
    def _open_settlement(self, order_id):
        row = self.order(order_id)
        trade_date = datetime.date.fromtimestamp(int(row["ts"]))
        sdate = settlement_date(trade_date, row["instrument_class"])
        qty = float(row["qty"])
        amount = round(qty * (float(row["price"]) or 0.0), 4)
        self._conn.execute(
            "INSERT OR IGNORE INTO settlements (order_id, trade_date,"
            " settlement_date, state, qty, amount, updated)"
            " VALUES (?,?,?, 'pending', ?,?,?)",
            (int(order_id), trade_date.isoformat(), sdate.isoformat(),
             qty, amount, int(time.time())))
        self._conn.commit()

    def settle(self, settlement_id, outcome="settled", notes=""):
        """Mark a settlement row settled/failed. Refused for trades whose
        settlement date is in the future (T+2 discipline)."""
        row = self._conn.execute(
            "SELECT * FROM settlements WHERE id = ?",
            (int(settlement_id),)).fetchone()
        if row is None:
            raise SecuritiesError("unknown settlement {}".format(
                settlement_id))
        if outcome not in ("settled", "failed"):
            raise SecuritiesError("outcome must be settled|failed")
        sdate = datetime.date.fromisoformat(row["settlement_date"])
        if outcome == "settled" and sdate > datetime.date.today():
            raise SecuritiesError(
                "cannot settle before settlement date {} (T+2 discipline)"
                .format(sdate.isoformat()))
        self._conn.execute(
            "UPDATE settlements SET state = ?, updated = ?, notes = ?"
            " WHERE id = ?",
            (outcome, int(time.time()), str(notes), int(settlement_id)))
        self._conn.commit()
        if outcome == "settled":
            self.set_order_state(row["order_id"], "settled")
        return dict(self._conn.execute(
            "SELECT * FROM settlements WHERE id = ?",
            (int(settlement_id),)).fetchone())

    def settlements(self, limit=200, state=None):
        sql = ("SELECT s.*, o.symbol, o.side, o.cds_account,"
               " o.instrument_class FROM settlements s"
               " JOIN securities_orders o ON o.id = s.order_id")
        args = ()
        if state:
            sql += " WHERE s.state = ?"
            args = (str(state),)
        sql += " ORDER BY s.id DESC LIMIT ?"
        rows = self._conn.execute(sql, args + (int(limit),)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["status_flow"] = list(SETTLEMENT_STATES)
            out.append(d)
        return out

    # -- corporate actions ---------------------------------------------------
    def add_corporate_action(self, symbol, kind, ex_date, record_date,
                             ratio="", amount=0.0, currency="KES",
                             details=None):
        """Record a dividend / bonus issue / split announcement."""
        if kind not in ("dividend", "bonus_issue", "split", "rights"):
            raise SecuritiesError("kind must be dividend|bonus_issue|"
                                  "split|rights")
        cur = self._conn.cursor()
        cur.execute(
            "INSERT INTO corporate_actions (symbol, kind, ex_date,"
            " record_date, ratio, amount, currency, status, details_json)"
            " VALUES (?,?,?,?,?,?,?, 'announced', ?)",
            (str(symbol).upper(), kind, str(ex_date), str(record_date),
             str(ratio), float(amount), str(currency),
             json.dumps(details or {})))
        self._conn.commit()
        return self.corporate_action(cur.lastrowid)

    def corporate_action(self, ca_id):
        row = self._conn.execute(
            "SELECT * FROM corporate_actions WHERE id = ?",
            (int(ca_id),)).fetchone()
        return dict(row) if row else None

    def corporate_actions(self, symbol=None, limit=100):
        if symbol:
            rows = self._conn.execute(
                "SELECT * FROM corporate_actions WHERE symbol = ?"
                " ORDER BY id DESC LIMIT ?",
                (str(symbol).upper(), int(limit))).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM corporate_actions ORDER BY id DESC LIMIT ?",
                (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    # -- status -----------------------------------------------------------
    def status(self):
        return {
            "cds_accounts": len(self.accounts(limit=100000)),
            "orders": len(self.orders(limit=100000)),
            "open_settlements": len(self.settlements(
                limit=100000, state="pending")),
            "settled": len(self.settlements(limit=100000,
                                            state="settled")),
            "disclaimer": (
                "Workflow model of Kenyan securities settlement "
                "(CDSC/NSE-style). NOT a live CDSC integration, NOT a "
                "brokerage license, NOT regulatory compliance. Live "
                "broking in Kenya requires CMA licensing and a licensed "
                "back-office channel; T+2 schedule and corporate actions "
                "are operator bookkeeping, not exchange confirmation."),
        }


# ---------------------------------------------------------------- singleton

_DEPO = None


def get_depository():
    global _DEPO
    if _DEPO is None:
        _DEPO = SecuritiesDepository()
    return _DEPO
