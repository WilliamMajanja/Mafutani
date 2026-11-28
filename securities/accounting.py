"""Double-entry accounting core for Mafutani. Stdlib only.

A small but complete double-entry engine: chart of accounts, journals,
postings, running ledgers, trial balance, profit & loss and balance sheet
-- plus the document-producing workflows (invoices, receipts, statements)
that a trading/investing operator actually uses day to day.

Design rules that keep this honest and useful:

  * Every entry is validated: debits must equal credits, accounts must
    exist in the chart, amounts must be positive per line and the posting
    is atomic (a rejected entry leaves no partial rows).
  * The chart is a standard 1xxx-5xxx layout (Assets, Liabilities,
    Equity, Income, Expenses) with the Kenyan trading context in mind
    (cash, bank, CDS settlement receivable, trading revenue, brokerage
    income, MPESA float), but nothing here is tax or IFRS advice -- the
    engine books what it is told and says so.
  * Invoices and receipts are *documents that post*. Creating an invoice
    records the receivable and the revenue; a receipt settles the
    receivable against cash/bank. Every document carries a sequential
    number, a printable rendering (see securities/documents.py) and a
    disclaimer that it is operator bookkeeping, not a tax invoice unless
    the operator's own compliance says so.
  * Skill tiers (securities/skill.py) gate *views*: level 1 sees
    invoices/receipts and simple balances; level 5 sees the full trial
    balance, ledgers, P&L and balance sheet. The engine computes
    everything regardless; the tier chooses what is exposed.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time

ACCOUNTING_DB = os.environ.get("MAFUTANI_ACCOUNTING_DB",
                               os.path.join("data", "accounting.db"))

#: Default chart of accounts. (code, name, class). Classes: asset,
#: liability, equity, income, expense.
DEFAULT_CHART = (
    ("1000", "Cash on Hand", "asset"),
    ("1010", "Bank Account (KES)", "asset"),
    ("1020", "Bank Account (USD)", "asset"),
    ("1050", "CDS Settlement Receivable", "asset"),
    ("1060", "MPESA Float", "asset"),
    ("1100", "Inventory / Securities Held", "asset"),
    ("1101", "Trade Debtors", "asset"),
    ("1200", "Office Equipment", "asset"),
    ("2000", "Accounts Payable", "liability"),
    ("2050", "CDS Settlement Payable", "liability"),
    ("2100", "VAT Payable (informational)", "liability"),
    ("2150", "Client Deposits Held", "liability"),
    ("3000", "Owner's Equity", "equity"),
    ("3100", "Retained Earnings", "equity"),
    ("4000", "Brokerage / Commission Income", "income"),
    ("4010", "Trading Revenue", "income"),
    ("4020", "Interest Income", "income"),
    ("4030", "Sundry Income", "income"),
    ("5000", "Brokerage Fees Expense", "expense"),
    ("5010", "Regulatory Fees Expense", "expense"),
    ("5020", "Bank Charges", "expense"),
    ("5030", "Rent & Utilities", "expense"),
    ("5040", "Salaries & Wages", "expense"),
    ("5050", "Software & Data", "expense"),
    ("5060", "Sundry Expense", "expense"),
)

CLASSES = {"asset", "liability", "equity", "income", "expense"}


class AccountingError(ValueError):
    pass


class LedgerEngine:
    """Double-entry bookkeeping over a local SQLite file (or ':memory:').

    Tables are created lazily (CREATE TABLE IF NOT EXISTS) so the engine
    never needs a migration step and can be pointed at any path.
    """

    def __init__(self, db_path=None, chart=None):
        self.db_path = str(db_path or ACCOUNTING_DB)
        if self.db_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.db_path))
            if parent and not os.path.exists(parent):
                os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._create_tables()
        self._seed_chart(chart or DEFAULT_CHART)

    # -- schema -----------------------------------------------------------
    def _create_tables(self):
        cur = self._conn.cursor()
        cur.execute(
            "CREATE TABLE IF NOT EXISTS accounts ("
            " code TEXT PRIMARY KEY, name TEXT NOT NULL,"
            " class TEXT NOT NULL)")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS journals ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " ref TEXT NOT NULL DEFAULT '', narration TEXT NOT NULL DEFAULT '',"
            " kind TEXT NOT NULL DEFAULT 'journal',"
            " ts INTEGER NOT NULL, operator TEXT NOT NULL DEFAULT '',"
            " details_json TEXT NOT NULL DEFAULT '{}')")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS entries ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " journal_id INTEGER NOT NULL REFERENCES journals(id),"
            " account TEXT NOT NULL, dr REAL NOT NULL DEFAULT 0,"
            " cr REAL NOT NULL DEFAULT 0)")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS invoices ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " number TEXT NOT NULL UNIQUE, customer TEXT NOT NULL,"
            " customer_ref TEXT NOT NULL DEFAULT '',"
            " issued INTEGER NOT NULL, due INTEGER NOT NULL,"
            " status TEXT NOT NULL DEFAULT 'open',"
            " amount REAL NOT NULL, vat REAL NOT NULL DEFAULT 0,"
            " total REAL NOT NULL, journal_id INTEGER,"
            " items_json TEXT NOT NULL DEFAULT '[]',"
            " notes TEXT NOT NULL DEFAULT '')")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS receipts ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " number TEXT NOT NULL UNIQUE, invoice_number TEXT NOT NULL,"
            " amount REAL NOT NULL, method TEXT NOT NULL DEFAULT 'cash',"
            " ts INTEGER NOT NULL, journal_id INTEGER,"
            " operator TEXT NOT NULL DEFAULT '')")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_entries_account"
            " ON entries (account)")
        self._conn.commit()

    def _seed_chart(self, chart):
        cur = self._conn.cursor()
        for code, name, cls in chart:
            cur.execute(
                "INSERT OR IGNORE INTO accounts (code, name, class)"
                " VALUES (?, ?, ?)", (code, name, cls))
        self._conn.commit()

    # -- accounts ---------------------------------------------------------
    def accounts(self):
        rows = self._conn.execute(
            "SELECT * FROM accounts ORDER BY code").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["balance"] = self.balance(d["code"])
            out.append(d)
        return out

    def add_account(self, code, name, cls):
        if cls not in CLASSES:
            raise AccountingError("unknown account class '{}'".format(cls))
        try:
            self._conn.execute(
                "INSERT INTO accounts (code, name, class) VALUES (?,?,?)",
                (str(code), str(name), cls))
            self._conn.commit()
        except sqlite3.IntegrityError:
            raise AccountingError("account {} already exists".format(code))
        return {"code": str(code), "name": str(name), "class": cls}

    def balance(self, code):
        """Signed balance: assets/expenses debit-positive, others
        credit-positive. Never raises."""
        row = self._conn.execute(
            "SELECT dr, cr FROM entries WHERE account = ?",
            (str(code),)).fetchall()
        dr = sum(r["dr"] for r in row)
        cr = sum(r["cr"] for r in row)
        cls = self._conn.execute(
            "SELECT class FROM accounts WHERE code = ?",
            (str(code),)).fetchone()
        cls = cls["class"] if cls else "asset"
        if cls in ("asset", "expense"):
            return round(dr - cr, 4)
        return round(cr - dr, 4)

    def account(self, code):
        row = self._conn.execute(
            "SELECT * FROM accounts WHERE code = ?", (str(code),)).fetchone()
        return dict(row) if row else None

    # -- journal ------------------------------------------------------------
    def post(self, lines, ref="", narration="", kind="journal",
             operator="", details=None):
        """Post one atomic double-entry journal.

        lines: [{account, dr, cr}, ...]; exactly one side per line;
        debits must equal credits; amounts positive.
        Returns the journal row with its entry ids.
        """
        if not lines:
            raise AccountingError("journal needs at least one line")
        total_dr = total_cr = 0.0
        for line in lines:
            code = str(line.get("account", ""))
            if self.account(code) is None:
                raise AccountingError("unknown account '{}'".format(code))
            dr = float(line.get("dr") or 0)
            cr = float(line.get("cr") or 0)
            if dr < 0 or cr < 0:
                raise AccountingError("negative amounts are not allowed")
            if bool(dr) == bool(cr):
                raise AccountingError(
                    "each line must be exactly one of dr/cr ({})".format(code))
            total_dr += dr
            total_cr += cr
        if abs(total_dr - total_cr) > 0.005:
            raise AccountingError(
                "unbalanced journal: dr {} != cr {}".format(total_dr,
                                                            total_cr))
        now = int(time.time())
        try:
            cur = self._conn.cursor()
            cur.execute(
                "INSERT INTO journals (ref, narration, kind, ts, operator,"
                " details_json) VALUES (?,?,?,?,?,?)",
                (str(ref), str(narration), str(kind), now, str(operator),
                 json.dumps(details or {})))
            jid = cur.lastrowid
            for line in lines:
                cur.execute(
                    "INSERT INTO entries (journal_id, account, dr, cr)"
                    " VALUES (?,?,?,?)",
                    (jid, str(line.get("account")),
                     float(line.get("dr") or 0),
                     float(line.get("cr") or 0)))
            self._conn.commit()
        except Exception:
            try:
                self._conn.rollback()
            except Exception:
                pass
            raise
        return self.journal(jid)

    def journal(self, jid):
        row = self._conn.execute(
            "SELECT * FROM journals WHERE id = ?", (jid,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        entries = self._conn.execute(
            "SELECT * FROM entries WHERE journal_id = ? ORDER BY id",
            (jid,)).fetchall()
        out["entries"] = [dict(e) for e in entries]
        return out

    def journals(self, limit=100, kind=None):
        sql = "SELECT * FROM journals"
        args = ()
        if kind:
            sql += " WHERE kind = ?"
            args = (str(kind),)
        sql += " ORDER BY id DESC LIMIT ?"
        return [dict(r) for r in self._conn.execute(
            sql, args + (int(limit),)).fetchall()]

    # -- reports -------------------------------------------------------------
    def trial_balance(self):
        """Debit and credit totals per account, plus the totals row."""
        rows = []
        for acc in self.accounts():
            cls = acc["class"]
            if cls in ("asset", "expense"):
                dr, cr = acc["balance"], 0.0
            else:
                dr, cr = 0.0, acc["balance"]
            if dr == 0 and cr == 0:
                continue
            rows.append({"code": acc["code"], "name": acc["name"],
                         "class": cls, "dr": round(dr, 4),
                         "cr": round(cr, 4)})
        total_dr = round(sum(r["dr"] for r in rows), 4)
        total_cr = round(sum(r["cr"] for r in rows), 4)
        return {"rows": rows, "total_dr": total_dr,
                "total_cr": total_cr,
                "balanced": abs(total_dr - total_cr) < 0.005}

    def ledger(self, code, limit=200):
        """Running balance for one account, oldest first.

        The `balance_after` column is the running balance *within the
        displayed window* (the window starts at zero); `closing_balance`
        is the account's true current balance, which may include entries
        older than the window.
        """
        acc = self.account(code)
        if acc is None:
            raise AccountingError("unknown account '{}'".format(code))
        rows = self._conn.execute(
            "SELECT e.*, j.ref, j.narration, j.ts FROM entries e"
            " JOIN journals j ON j.id = e.journal_id"
            " WHERE e.account = ? ORDER BY e.id DESC LIMIT ?",
            (str(code), int(limit))).fetchall()
        out = []
        running = 0.0
        for r in reversed(rows):  # oldest first
            d = dict(r)
            effect = (d["dr"] - d["cr"]) if acc["class"] in ("asset",
                                                             "expense") \
                else (d["cr"] - d["dr"])
            running += effect
            d["balance_after"] = round(running, 4)
            out.append(d)
        return {"account": acc, "rows": out,
                "closing_balance": self.balance(code)}

    def profit_and_loss(self):
        income = [a for a in self.accounts()
                  if a["class"] == "income" and a["balance"]]
        expenses = [a for a in self.accounts()
                    if a["class"] == "expense" and a["balance"]]
        total_income = round(sum(a["balance"] for a in income), 4)
        total_expenses = round(sum(a["balance"] for a in expenses), 4)
        return {"income": income, "expenses": expenses,
                "total_income": total_income,
                "total_expenses": total_expenses,
                "net_profit": round(total_income - total_expenses, 4)}

    def balance_sheet(self):
        assets = [a for a in self.accounts()
                  if a["class"] == "asset" and a["balance"]]
        liabilities = [a for a in self.accounts()
                       if a["class"] == "liability" and a["balance"]]
        equity = [a for a in self.accounts()
                  if a["class"] == "equity" and a["balance"]]
        pl = self.profit_and_loss()
        total_assets = round(sum(a["balance"] for a in assets), 4)
        total_liabilities = round(sum(a["balance"] for a in liabilities), 4)
        total_equity = round(sum(a["balance"] for a in equity), 4) + \
            pl["net_profit"]
        return {"assets": assets, "liabilities": liabilities,
                "equity": equity, "retained_current_profit":
                    pl["net_profit"],
                "total_assets": total_assets,
                "total_liabilities": total_liabilities,
                "total_equity": total_equity,
                "balanced": abs(total_assets - (total_liabilities +
                                                total_equity)) < 0.005,
                "note": "Simplified internal view; not an audited or IFRS "
                        "financial statement."}

    # -- documents ----------------------------------------------------------
    def _next_number(self, prefix, table):
        # Sequential per month within one document class.
        if table == "invoices":
            row = self._conn.execute(
                "SELECT COUNT(*) FROM invoices WHERE number LIKE ?",
                (prefix + "%",)).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM receipts WHERE number LIKE ?",
                (prefix + "%",)).fetchone()
        n = int(row[0]) + 1
        return "{}{:05d}".format(prefix, n)

    def create_invoice(self, customer, items, due_days=14, vat_rate=None,
                       operator="", notes="", customer_ref=""):
        """Create an invoice and post the double entry behind it.

        items: [{description, qty, unit_price}] (net of VAT).
        Posts: dr Trade Debtors (1101, falling back to 1050), cr
        Brokerage/Commission Income (4000) -- plus cr VAT Payable (2100)
        when a VAT rate is configured. VAT is informational bookkeeping,
        NOT tax advice: the operator's own compliance determines whether
        the document is a tax invoice.
        """
        if not customer or not items:
            raise AccountingError("invoice needs a customer and items")
        debtors = "1101" if self.account("1101") else "1050"
        amount = 0.0
        norm_items = []
        for it in items:
            qty = float(it.get("qty") or 0)
            unit = float(it.get("unit_price") or 0)
            if qty <= 0 or unit < 0:
                raise AccountingError("invoice items need qty > 0, unit >= 0")
            line = {"description": str(it.get("description") or ""),
                    "qty": qty, "unit_price": unit,
                    "line_total": round(qty * unit, 4)}
            amount += line["line_total"]
            norm_items.append(line)
        amount = round(amount, 4)
        if vat_rate is None:
            try:
                vat_rate = float(os.environ.get("MAFUTANI_VAT_RATE", "0"))
            except Exception:
                vat_rate = 0.0
        vat = round(amount * vat_rate, 4)
        total = round(amount + vat, 4)
        now = int(time.time())
        number = self._next_number(
            "INV-{}".format(time.strftime("%Y%m", time.gmtime())),
            "invoices")
        jid = None
        if debtors:
            j = self.post([
                {"account": debtors, "dr": total},
                {"account": "4000", "cr": amount},
            ] + ([{"account": "2100", "cr": vat}] if vat > 0 else []),
                ref=number, narration="Invoice {}".format(number),
                kind="invoice", operator=operator)
            jid = j["id"]
        self._conn.execute(
            "INSERT INTO invoices (number, customer, customer_ref, issued,"
            " due, status, amount, vat, total, journal_id, items_json, notes)"
            " VALUES (?,?,?,?,?, 'open', ?,?,?,?,?,?)",
            (number, str(customer), str(customer_ref), now,
             now + int(due_days) * 86400, amount, vat, total, jid,
             json.dumps(norm_items), str(notes)))
        self._conn.commit()
        return self.invoice(number)

    def invoice(self, number):
        row = self._conn.execute(
            "SELECT * FROM invoices WHERE number = ?",
            (str(number),)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["items"] = json.loads(out.get("items_json") or "[]")
        paid = self._paid_for(number)
        out["paid"] = paid
        out["balance_due"] = round(out["total"] - paid, 4)
        out["status"] = ("paid" if out["balance_due"] <= 0.005 else
                         ("overdue" if out["due"] < int(time.time())
                          else "open"))
        return out

    def invoices(self, limit=100):
        rows = self._conn.execute(
            "SELECT * FROM invoices ORDER BY id DESC LIMIT ?",
            (int(limit),)).fetchall()
        return [self.invoice(r["number"]) for r in rows]

    def _paid_for(self, invoice_number):
        row = self._conn.execute(
            "SELECT SUM(amount) FROM receipts WHERE invoice_number = ?",
            (str(invoice_number),)).fetchone()
        return float(row[0] or 0.0)

    def create_receipt(self, invoice_number, amount, method="cash",
                       operator=""):
        """Settle (part of) an invoice. Posts dr cash/bank, cr debtors."""
        inv = self.invoice(invoice_number)
        if inv is None:
            raise AccountingError("unknown invoice '{}'".format(
                invoice_number))
        amount = float(amount)
        if amount <= 0:
            raise AccountingError("receipt amount must be > 0")
        if amount > inv["balance_due"] + 0.005:
            raise AccountingError(
                "receipt {} exceeds balance due {}".format(
                    amount, inv["balance_due"]))
        number = self._next_number(
            "RCP-{}".format(time.strftime("%Y%m", time.gmtime())),
            "receipts")
        account = "1000" if method in ("cash", "mpesa") else "1010"
        j = self.post([
            {"account": account, "dr": amount},
            {"account": "1050", "cr": amount},
        ], ref=number, narration="Receipt for {}".format(invoice_number),
            kind="receipt", operator=operator)
        self._conn.execute(
            "INSERT INTO receipts (number, invoice_number, amount, method,"
            " ts, journal_id, operator) VALUES (?,?,?,?,?,?,?)",
            (number, str(invoice_number), amount, str(method),
             int(time.time()), j["id"], str(operator)))
        self._conn.commit()
        return self.receipt(number)

    def receipt(self, number):
        row = self._conn.execute(
            "SELECT * FROM receipts WHERE number = ?",
            (str(number),)).fetchone()
        return dict(row) if row else None

    def receipts(self, limit=100):
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM receipts ORDER BY id DESC LIMIT ?",
            (int(limit),)).fetchall()]

    def close(self):
        try:
            self._conn.close()
        except Exception:
            pass


_ENGINES = {}


def get_engine(db_path=None):
    key = str(db_path or ACCOUNTING_DB)
    eng = _ENGINES.get(key)
    if eng is None:
        eng = LedgerEngine(db_path)
        _ENGINES[key] = eng
    return eng
