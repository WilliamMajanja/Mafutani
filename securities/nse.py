"""Nairobi Securities Exchange reference data. Stdlib only.

A *static catalogue* of representative NSE instruments (equities and
bonds) with board lots and instrument classes, kept as data so the
CDSC/securities workflows have something concrete to validate against.

Explicitly NOT a live market feed and NOT exchange-confirmed: symbols,
board lots and listings change; operators must treat this as a starting
catalogue and verify against the NSE's official publications. The
provenance gate discipline used elsewhere in this repo applies: nothing
here is ever quoted as an observed market price.
"""

NSE_REFERENCE = {
    "SCOM": {"name": "Safaricom PLC", "class": "equity", "board_lot": 100},
    "EQTY": {"name": "Equity Group Holdings", "class": "equity",
             "board_lot": 100},
    "KCB": {"name": "KCB Group", "class": "equity", "board_lot": 100},
    "EABL": {"name": "East African Breweries", "class": "equity",
             "board_lot": 100},
    "COOP": {"name": "Co-operative Bank of Kenya", "class": "equity",
             "board_lot": 100},
    "ABSA": {"name": "Absa Bank Kenya", "class": "equity",
             "board_lot": 100},
    "BAT": {"name": "BAT Kenya", "class": "equity", "board_lot": 100},
    "KEGN": {"name": "KenGen", "class": "equity", "board_lot": 100},
    "KPLC": {"name": "Kenya Power", "class": "equity", "board_lot": 100},
    "NCBA": {"name": "NCBA Group", "class": "equity", "board_lot": 100},
    "FXP1": {"name": "Treasury bond (representative, class marker)",
             "class": "gov_bond", "board_lot": 100},
    "CPB1": {"name": "Corporate bond (representative, class marker)",
             "class": "corporate_bond", "board_lot": 100},
}

CLASS_LABELS = {
    "equity": "Equity (NSE listed)",
    "corporate_bond": "Corporate bond",
    "gov_bond": "Government bond",
    "tbill": "Treasury bill (91/182/364-day)",
    "reit": "Real Estate Investment Trust",
    "etf": "Exchange-Traded Fund",
}


def lookup(symbol):
    return NSE_REFERENCE.get(str(symbol or "").strip().upper())


def catalogue():
    return [{"symbol": k, **v} for k, v in sorted(NSE_REFERENCE.items())]


def note():
    return ("Static reference catalogue, not a live feed and not "
            "exchange-confirmed; verify against NSE publications before "
            "use.")
