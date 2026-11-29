"""Dev account ledger: the canonical source of local login credentials.

Both `scripts/seed.py` (which writes these credentials) and the server's
boot log (which prints them) import from here, so the two can never drift.

Scope and safety
----------------
* Only `@local` accounts are managed. External accounts (e.g. gmail) are
  listed in the ledger but their passwords are NEVER shown or reset.
* The entire managed-account system is OFF unless the operator enables
  it explicitly (`MAFUTANI_ALLOW_DEV_ACCOUNTS=1`). A stock deployment
  has no known credentials: nothing is seeded and nothing is printed.
* When enabled, every managed account uses ONE operator-chosen password
  from `MAFUTANI_DEV_ACCOUNT_PASSWORD` (no default): no password literal
  exists in this repository. Without it, managed accounts are refused.
* `boot()` additionally refuses to print unless dev mode
  (`ledger_enabled`), and `PRINT_ACCOUNTS=0` turns printing off.
"""

import os

LOCAL_SUFFIX = "@local"
# SQL LIKE pattern matching every managed account.
LOCAL_PATTERN = "%" + LOCAL_SUFFIX


def dev_accounts_allowed():
    """Managed dev accounts are OFF unless the operator opts in."""
    return os.environ.get("MAFUTANI_ALLOW_DEV_ACCOUNTS", "0") == "1"


def dev_password():
    """The operator-chosen password for every managed account.

    Empty unless configured: managed accounts are unusable (refused)
    without it, so no known credential ever exists by default."""
    return os.environ.get("MAFUTANI_DEV_ACCOUNT_PASSWORD", "")


def is_managed(email):
    """True for accounts whose password this project controls."""
    return str(email or "").strip().lower().endswith(LOCAL_SUFFIX)


def password_for(email):
    """The password currently expected for `email`, or None if untouched.

    Returns None whenever the dev-account system is disabled or no
    operator password is configured -- a known credential must never be
    derivable from code alone."""
    if not dev_accounts_allowed() or not dev_password():
        return None
    if not is_managed(email):
        return None
    return dev_password()


def tier_for(email):
    """Configured tier for a managed account, else None.

    Tier assignments are operator policy: an env list of
    `email=tier` pairs (`MAFUTANI_DEV_ACCOUNT_TIERS`), defaulting to
    Free. No tier is hardcoded for any account."""
    if not dev_accounts_allowed() or not is_managed(email):
        return None
    raw = os.environ.get("MAFUTANI_DEV_ACCOUNT_TIERS", "")
    for pair in raw.split(","):
        pair = pair.strip()
        if "=" in pair:
            addr, tier = pair.split("=", 1)
            if addr.strip().lower() == str(email).strip().lower():
                return tier.strip() or "Free"
    return "Free"


def ledger_enabled():
    """Whether printing credentials to stdout is permitted.

    Enabled by default for local dev, disabled in production and whenever
    `PRINT_ACCOUNTS=0`."""
    if not dev_accounts_allowed():
        return False
    flag = os.environ.get("PRINT_ACCOUNTS")
    if flag is not None:
        return flag.strip().lower() not in ("0", "false", "no", "off")
    env = (os.environ.get("APP_ENV") or os.environ.get("ENV") or "").lower()
    return env not in ("prod", "production")


def format_ledger(conn):
    """Return the account/password table as a list of lines.

    Never raises: returns a single explanatory line on failure so a boot
    log can't be taken down by this cosmetic feature."""
    try:
        rows = conn.execute(
            "SELECT id, email, tier, disabled, totp_enabled FROM users"
            " ORDER BY id").fetchall()
    except Exception as e:
        return ["accounts: unavailable ({})".format(e)]
    lines = ["", "Local accounts ({}):".format(len(rows)),
             "  {:<4} {:<30} {:<14} {:<7} {:<5} password".format(
                 "id", "email", "tier", "state", "2fa")]
    for r in rows:
        em = r["email"]
        if is_managed(em):
            pw = password_for(em) or "(dev accounts disabled)"
        else:
            pw = "(external - not managed)"
        lines.append("  {:<4} {:<30} {:<14} {:<7} {:<5} {}".format(
            r["id"], em, r["tier"],
            "disabled" if r["disabled"] else "ok",
            "on" if r["totp_enabled"] else "off",
            pw))
    return lines
