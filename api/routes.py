"""HTTP API routes. Stdlib only.

Exposes class Router with method dispatch(handler) -> True if handled else False.
Works with http.server BaseHTTPRequestHandler (duck-typed; no import of it here).

Auth: Cookie `session=<token>`; CSRF: POST/DELETE require `X-CSRF` header
matching the session's csrf_token (signup/login exempt).

All engine imports are lazy with fallbacks so the server boots even if
engines/ is absent.
"""

import hmac
import json
import os
import secrets
import time
import threading
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# removed: Minima integration
# removed: Minima integration
# removed: Minima integration
# removed: Minima integration
# removed: Minima integration
# removed: Minima integration
# removed: Minima integration
# Minima integration removed: CommCoin/MFT + Daraja are primary.


_BOOT_TS = time.time()  # process start approx (routes imported at boot)

# ---------------------------------------------------------------- lazy core


def _load(modname, names):
    try:
        mod = __import__(modname, fromlist=names)
        return {n: getattr(mod, n) for n in names if hasattr(mod, n)}
    except Exception:
        return {}


def _db_connect():
    try:
        from data.db import connect
        return connect()
    except Exception:
        import sqlite3
        path = os.environ.get("DB_PATH", os.path.join("data", "trading.db"))
        parent = os.path.dirname(os.path.abspath(path))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
        except Exception:
            pass
        return conn


def _row_to_dict(row):
    if row is None:
        return None
    try:
        return {k: row[k] for k in row.keys()}
    except Exception:
        try:
            return dict(row)
        except Exception:
            return {"value": row}


def _f(x, default=0.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    if v != v or v in (float("inf"), float("-inf")):
        return default
    return v


# ---------------------------------------------------------------- http helpers


def _send_json(handler, obj, status=200, extra_headers=None):
    body = json.dumps(obj).encode("utf-8")
    handler.send_response(int(status))
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    for k, v in (extra_headers or {}).items():
        # Guard against HTTP response splitting from untrusted header data.
        hk = str(k).replace("\r", "").replace("\n", "")
        hv = str(v).replace("\r", "").replace("\n", "")
        if hk and "\x00" not in hk:
            handler.send_header(hk, hv)
    handler.end_headers()
    try:
        handler.wfile.write(body)
    except Exception:
        pass
    return True


def _csv_field(v):
    """One CSV cell, neutralising spreadsheet formula injection.

    Audit rows carry operator-supplied strings -- a `details_json` with a
    free-text reason, an email, a client IP. Excel and LibreOffice treat a
    cell beginning with = + - @ as a formula and evaluate it on open, so an
    audit export is an injection vector aimed at whoever reads the file
    last. Prefixing a single quote makes the cell inert text without
    changing the value a human sees.
    """
    s = "" if v is None else str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        s = "'" + s
    return s


def _send_csv(handler, columns, rows, filename="export.csv"):
    """Text/csv download. Mirrors _send_json's response shape."""
    out = [",".join('"{}"'.format(c) for c in columns)]
    for row in rows:
        out.append(",".join('"{}"'.format(_csv_field(row.get(c)))
                            .replace('"', '""') for c in columns))
    body = ("\r\n".join(out) + "\r\n").encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/csv; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    # RFC 6266: the filename is quoted and stripped of quotes/CR/LF so a
    # caller cannot inject a second header through it.
    safe_fn = "".join(ch for ch in str(filename)
                      if ch.isalnum() or ch in "-_. ").strip() or "export.csv"
    handler.send_header("Content-Disposition",
                        'attachment; filename="{}"'.format(safe_fn))
    handler.end_headers()
    try:
        handler.wfile.write(body)
    except Exception:
        pass
    return True


# -- per-symbol total volume cache -------------------------------------
# Summing candles_1m per request (43k rows x 36 symbols) is ~10s on slow
# filesystems (WSL /mnt/c). Cache the aggregate and refresh lazily.
_VOL_CACHE = {"ts": 0.0, "vols": {}, "lock": threading.Lock()}
# The summary table is authoritative, so the in-process cache is only
# there to collapse a burst of concurrent screener/exchanges/analysis
# requests into one read.
VOL_CACHE_TTL = 5.0  # seconds

# tf -> table, for /api/candles. A fixed map rather than a formatted string
# so no user-supplied value can ever reach the SQL text. Adding a resolution
# means adding a row here, never a new string-building path.
_CANDLE_TABLES = {"1m": "candles_1m", "1d": "candles_1d"}


def refresh_symbol_volume(conn):
    """Rebuild the symbol_volume summary from candles_1m.

    Marks the summary fresh. Call after any bulk candle import; the screener
    otherwise reads the materialised totals instead of re-aggregating
    1.5M rows per request.
    """
    try:
        conn.execute("DELETE FROM symbol_volume")
        conn.execute(
            "INSERT INTO symbol_volume (symbol, total_volume, candle_rows,"
            " built_at, stale)"
            " SELECT symbol, COALESCE(SUM(volume),0), COUNT(*), ?, 0"
            " FROM candles_1m GROUP BY symbol",
            (int(time.time()),))
        conn.commit()
    except Exception:
        pass
    invalidate_volume_cache()
    return True


def invalidate_symbol_volume(conn=None):
    """Flag the summary as stale so the next read rebuilds it.

    Used by the CSV importer, which can add candles behind the API's back.
    """
    try:
        (conn or _db_connect()).execute(
            "UPDATE symbol_volume SET stale = 1")
        (conn or _db_connect()).commit()
    except Exception:
        pass
    invalidate_volume_cache()
    return True


def invalidate_volume_cache():
    with _VOL_CACHE["lock"]:
        _VOL_CACHE["ts"] = 0.0
        _VOL_CACHE["vols"] = {}


def _aggregate_volumes(conn):
    """Full re-aggregation, persisted into the summary table."""
    vols = {}
    try:
        for r in conn.execute(
                "SELECT symbol, COALESCE(SUM(volume),0) AS v"
                " FROM candles_1m GROUP BY symbol"):
            vols[str(r["symbol"])] = float(r["v"] or 0)
    except Exception:
        return {}
    try:
        conn.execute("DELETE FROM symbol_volume")
        conn.execute(
            "INSERT OR REPLACE INTO symbol_volume"
            " (symbol, total_volume, candle_rows, built_at, stale)"
            " SELECT symbol, COALESCE(SUM(volume),0), COUNT(*), ?, 0"
            " FROM candles_1m GROUP BY symbol",
            (int(time.time()),))
        conn.commit()
    except Exception:
        pass
    return vols


def volume_by_symbol(conn):
    """symbol -> total candle volume.

    Reads the materialised `symbol_volume` summary. If the table is empty or
    flagged stale (a bulk candle import happened), it is rebuilt once and
    then served from the summary. A short in-process cache absorbs the
    burst of screener/exchanges/analysis requests that hit this together.
    """
    now = time.time()
    with _VOL_CACHE["lock"]:
        if _VOL_CACHE["vols"] and now - _VOL_CACHE["ts"] < VOL_CACHE_TTL:
            return dict(_VOL_CACHE["vols"])
    vols = {}
    try:
        needs_build = False
        row = conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(stale),0) s FROM symbol_volume"
        ).fetchone()
        if row is not None:
            needs_build = (int(row["n"] or 0) == 0) or (int(row["s"] or 0) > 0)
        if needs_build:
            vols = _aggregate_volumes(conn)
        else:
            for r in conn.execute("SELECT symbol, total_volume FROM symbol_volume"):
                vols[str(r["symbol"])] = float(r["total_volume"] or 0)
    except Exception:
        # No summary table (very old DB): fall back to the live aggregate.
        try:
            for r in conn.execute(
                    "SELECT symbol, COALESCE(SUM(volume),0) AS v"
                    " FROM candles_1m GROUP BY symbol"):
                vols[str(r["symbol"])] = float(r["v"] or 0)
        except Exception:
            return {}
    with _VOL_CACHE["lock"]:
        _VOL_CACHE["vols"] = vols
        _VOL_CACHE["ts"] = now
    return dict(vols)


# CFTC market names do not match app symbols. "GOLD - COMMODITY EXCHANGE
# INC." has to become XAUUSD, and picking the wrong contract means showing
# a real, correctly-parsed number about the wrong market -- which is worse
# than showing nothing at all.
#
# Exact market-name matches only. No fuzzy or substring fallback: a
# partial match on "GOLD" also catches "GOLD -1 TROY OUNCE" and
# "MICRO GOLD", and a screener row quietly showing the wrong contract's
# positioning is precisely the failure this table exists to prevent.
#
# Every string below was verified against the live 2026-09-29 reports.
# The first draft was written from memory and 11 of 21 were wrong
# ("NATURAL GAS - NYMEX" does not exist; it is "NAT GAS NYME - NEW YORK
# MERCANTILE EXCHANGE"), which is exactly the kind of error that fails
# silently by never matching. tests/test_cot_overlay.py re-verifies every
# entry against stored rows, so a CFTC rename fails a test instead of
# quietly dropping a symbol off the screener.
#
# Symbols absent from this table are reported as unmatched rather than
# guessed. That is a deliberate gap, not an oversight: BTCUSD, ETHUSD and
# AAPL have no CFTC futures contract. BRENT is also absent -- the reports
# carry "BRENT LAST DAY" and Brent/WTI spreads, neither of which is the
# Brent front contract the app quotes, and a near-match would be worse
# than an honest gap.
COT_CONTRACT_MAP = {
    # energy
    "WTI":       "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
    "NGAS":      "NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE",
    "GASOLINE":  "GASOLINE RBOB - NEW YORK MERCANTILE EXCHANGE",
    "HEATOIL":   "NY HARBOR ULSD - NEW YORK MERCANTILE EXCHANGE",
    # metals
    "XAUUSD":    "GOLD - COMMODITY EXCHANGE INC.",
    "XAGUSD":    "SILVER - COMMODITY EXCHANGE INC.",
    "XPTUSD":    "PLATINUM - NEW YORK MERCANTILE EXCHANGE",
    "XPDUSD":    "PALLADIUM - NEW YORK MERCANTILE EXCHANGE",
    "COPPER":    "COPPER- #1 - COMMODITY EXCHANGE INC.",
    "ALUM":      "ALUMINUM MWP - COMMODITY EXCHANGE INC.",
    # grains & oilseeds
    "WHEAT":     "WHEAT-SRW - CHICAGO BOARD OF TRADE",
    "CORN":      "CORN - CHICAGO BOARD OF TRADE",
    "OATS":      "OATS - CHICAGO BOARD OF TRADE",
    "RRICE":     "ROUGH RICE - CHICAGO BOARD OF TRADE",
    "SOYBEANS":  "SOYBEANS - CHICAGO BOARD OF TRADE",
    "SOYOIL":    "SOYBEAN OIL - CHICAGO BOARD OF TRADE",
    "SOYMEAL":   "SOYBEAN MEAL - CHICAGO BOARD OF TRADE",
    # softs
    "COTTON":    "COTTON NO. 2 - ICE FUTURES U.S.",
    "COFFEE":    "COFFEE C - ICE FUTURES U.S.",
    "COCOA":     "COCOA - ICE FUTURES U.S.",
    "SUGAR":     "SUGAR NO. 11 - ICE FUTURES U.S.",
    "OJ":        "FRZN CONCENTRATED ORANGE JUICE - ICE FUTURES U.S.",
    # livestock
    "LHOGS":     "LEAN HOGS - CHICAGO MERCANTILE EXCHANGE",
    "LCATTLE":   "LIVE CATTLE - CHICAGO MERCANTILE EXCHANGE",
    "FCATTLE":   "FEEDER CATTLE - CHICAGO MERCANTILE EXCHANGE",
}

# Financials live in the TFF report, not the commodity one. Kept separate
# because the trader classifications differ -- a EURUSD net from the
# legacy report and one from TFF are different measurements. Gold and
# silver are deliberately absent: they are physical commodities and are
# reported in the disaggregated family, not TFF.
COT_CONTRACT_MAP_TFF = {
    "EURUSD": "EURO FX - CHICAGO MERCANTILE EXCHANGE",
    "GBPUSD": "BRITISH POUND - CHICAGO MERCANTILE EXCHANGE",
}

# Which report a symbol's positioning should be read from.
COT_REPORT_FOR = {}
for _s in COT_CONTRACT_MAP:
    COT_REPORT_FOR.setdefault(_s, "disagg_comb")
for _s in COT_CONTRACT_MAP_TFF:
    COT_REPORT_FOR.setdefault(_s, "tff_comb")


def _cot_resolver(conn, weeks=156):
    """Return fn(symbol) -> COT block for the analysis overlay.

    Resolves every mapped symbol once, up front. The alternative -- a
    query per symbol inside the scan loop -- meant 40 near-identical
    LIKE queries over a 1.4M-row table on every screener page.

    Returns a refusal-shaped block for anything it cannot answer, because
    `analyze_symbol` has to be able to distinguish "no COT for this
    symbol" from "COT for this symbol is neutral".
    """
    try:
        from data import cotstore as _cs
    except ImportError:
        return lambda s: {"available": False, "reason": "cot store unavailable"}

    wanted = {}
    for sym, report in COT_REPORT_FOR.items():
        wanted.setdefault(report, set()).add(sym)

    cache = {}
    any_data = False
    for report, syms in wanted.items():
        if not _cs.table_summary(conn, report):
            continue
        any_data = True
        table = (COT_CONTRACT_MAP if report.startswith("disagg")
                 else COT_CONTRACT_MAP_TFF)
        for sym in syms:
            market = table.get(sym)
            if not market:
                continue
            try:
                found = _cs.search_markets(conn, market, report, limit=40)
            except Exception:
                found = []
            exact = [m for m in found if m.get("market") == market]
            if not exact:
                cache[sym] = {"available": False,
                              "reason": "CFTC contract not stored: " + market}
                continue
            try:
                cache[sym] = _cs.analyse_contract(
                    conn, exact[0]["contract_code"], report=report,
                    weeks=weeks)
            except Exception:
                cache[sym] = {"available": False,
                              "reason": "COT analysis failed for " + sym}

    def resolve(sym):
        key = str(sym or "").strip().upper()
        if key in cache:
            return cache[key]
        if not any_data:
            return {"available": False,
                    "reason": "no COT data stored - run scripts/ingest_cot.py"}
        if key not in COT_REPORT_FOR:
            return {"available": False,
                    "reason": "no CFTC futures contract maps to " + key}
        return {"available": False,
                "reason": "CFTC contract not stored for " + key}

    return resolve


def _err(handler, msg, status=400, extra=None):
    payload = {"error": str(msg)}
    if extra:
        payload.update(extra)
    # A native form submit cannot read a JSON error body, so redirect back
    # to the login page with the reason in the fragment (never the query
    # string) and render the SPA, which shows #login-error.
    try:
        if _wants_html(handler):
            from urllib.parse import quote
            return _redirect(handler, "/#/login?e=" + quote(str(msg)[:200]))
    except Exception:
        pass
    return _send_json(handler, payload, status=status)


def _client_ip(h):
    """Best-effort client IP for throttling/audit. X-Forwarded-For aware."""
    try:
        fwd = h.headers.get("X-Forwarded-For") or ""
        if fwd:
            return fwd.split(",")[0].strip()[:64]
    except Exception:
        pass
    try:
        return (h.client_address[0] or "")[:64]
    except Exception:
        return ""


def _safe_json(text, default=None):
    """Tolerant json.loads for DB text columns; never raises."""
    if text is None:
        return [] if default is None else default
    if isinstance(text, (list, dict)):
        return text
    try:
        return json.loads(text)
    except Exception:
        return [] if default is None else default


def _dump_json(obj):
    """json.dumps that never raises (falls back to an empty list)."""
    try:
        return json.dumps(obj)
    except Exception:
        return "[]"


def _read_json(handler):
    """Parse a request body as JSON, or as a form when Content-Type says so.

    The form fallback exists so the login page still works if app.js fails
    to load: the browser then submits `application/x-www-form-urlencoded`,
    and rejecting it with "invalid json" would surface as a mysteriously
    broken login rather than a working one.
    """
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        length = 0
    if length <= 0:
        return {}, None
    if length > 1_000_000:
        return None, "body too large"
    try:
        raw = handler.rfile.read(length)
    except Exception as e:
        return None, "read error: {}".format(e)
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
    except Exception:
        return None, "invalid encoding"
    if not text.strip():
        return {}, None
    ctype = (handler.headers.get("Content-Type") or "").lower()
    if "application/x-www-form-urlencoded" in ctype:
        import urllib.parse as _up
        pairs = _up.parse_qsl(text, keep_blank_values=True)
        return dict(pairs), None
    try:
        data = json.loads(text)
    except Exception:
        return None, "invalid json"
    if not isinstance(data, dict):
        return None, "json body must be an object"
    return data, None


def _wants_html(handler):
    """True when the caller is a browser form navigation, not fetch().

    fetch() sets `Accept: application/json`; a native form submit does not.
    Used to answer auth requests with a 303 redirect instead of JSON, so
    the no-JS fallback lands the user on a real page.
    """
    try:
        accept = (handler.headers.get("Accept") or "").lower()
    except Exception:
        return False
    if "application/json" in accept:
        return False
    return "text/html" in accept


def _redirect(handler, location, extra_headers=None):
    """303 to `location`, carrying any extra headers (e.g. the session cookie).

    Used only for the no-JS form fallback. `Location` is rebuilt from a
    fixed, same-origin path and scrubbed, so it can never become an open
    redirect or carry a credential.

    `extra_headers` may be a dict or a list of (name, value) pairs --
    `_set_session_cookie` returns a dict, other helpers may return pairs.
    """
    try:
        from core.logsafe import redact_path
        target = redact_path(str(location or "/"))
    except Exception:
        target = "/"
    # A Location/header value must never carry CR or LF: redact_path keeps
    # non-sensitive text verbatim, so strip any line breaks here.
    target = target.replace("\r", "").replace("\n", "")
    if not target.startswith("/") or target.startswith("//"):
        target = "/"
    if isinstance(extra_headers, dict):
        pairs = list(extra_headers.items())
    else:
        try:
            pairs = [tuple(p) for p in (extra_headers or [])]
        except Exception:
            pairs = []
    try:
        handler.send_response(303)
        handler.send_header("Location", target)
        handler.send_header("Content-Length", "0")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Referrer-Policy", "no-referrer")
        for k, v in pairs:
            handler.send_header(str(k).replace("\r", "").replace("\n", ""),
                                str(v).replace("\r", "").replace("\n", ""))
        handler.end_headers()
    except Exception as e:
        # Do not swallow silently: an exception before end_headers() means
        # the client gets an empty response, which is very hard to debug.
        _log_redirect_failure(e)
    return True


def _log_redirect_failure(e):
    try:
        import sys
        sys.stderr.write("redirect failed: {}\n".format(e))
        sys.stderr.flush()
    except Exception:
        pass


def _cookies(handler):
    out = {}
    try:
        raw = handler.headers.get("Cookie") or ""
    except Exception:
        raw = ""
    for part in raw.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        out[k.strip()] = v.strip().strip('"')
    return out


def _session_token(handler):
    # Prefer cookie, fall back to X-Session header (for proxied/browser contexts)
    tok = _cookies(handler).get("session", "")
    if not tok:
        try:
            tok = handler.headers.get("X-Session", "") or ""
        except Exception:
            tok = ""
    return tok.strip()


def _get_user_and_session(conn, handler):
    token = _session_token(handler)
    if not token:
        return None, None
    try:
        sess = conn.execute("SELECT * FROM sessions WHERE token = ?", (token,)).fetchone()
    except Exception:
        return None, None
    if sess is None:
        return None, None
    try:
        sd = _row_to_dict(sess)
        if int(sd.get("expires_at", 0)) <= int(time.time()):
            return None, sd
        user = conn.execute(
            "SELECT * FROM users WHERE id = ? AND disabled = 0", (sd.get("user_id"),)
        ).fetchone()
        if user is None:
            return None, sd
        return user, sess
    except Exception:
        return None, None


def _check_csrf(handler, sess):
    if sess is None:
        return False
    try:
        sd = _row_to_dict(sess)
        expected = sd.get("csrf_token", "")
    except Exception:
        return False
    provided = (handler.headers.get("X-CSRF") or handler.headers.get("X-Csrf")
                or handler.headers.get("X-CSRF-Token") or handler.headers.get("X-Csrf-Token") or "")
    if not expected or not provided:
        return False
    import hmac
    try:
        return hmac.compare_digest(str(expected), str(provided))
    except Exception:
        return False


def _session_cookie_flags(handler=None):
    # Cross-origin/proxied frontends (e.g. Netlify -> tunnel/backend) need
    # SameSite=None; Secure. Browsers reject SameSite=None cookies without
    # Secure, which breaks local HTTP dev, so default to Lax for non-TLS.
    https = str(os.environ.get("HTTPS", "0")).lower() in ("1", "true", "yes")
    # Behind a TLS-terminating proxy, HTTPS may not reach the app process.
    # Opt in to trusting X-Forwarded-Proto so the Secure flag is set
    # automatically instead of relying on the operator remembering HTTPS=1.
    if not https and str(os.environ.get("MAFUTANI_TRUST_PROXY", "0")).lower() in ("1", "true", "yes") and handler is not None:
        try:
            xfp = (handler.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
            if xfp == "https":
                https = True
        except Exception:
            pass
    cross_site = str(os.environ.get("MAFUTANI_COOKIE_SAMESITE_NONE", "0")).lower() in ("1", "true", "yes")
    if https or cross_site:
        flags = "HttpOnly; SameSite=None"
        if https:
            flags += "; Secure"
        return flags
    return "HttpOnly; SameSite=Lax"


def _set_session_cookie(handler_extra, token):
    # returns extra_headers dict
    flags = _session_cookie_flags(handler_extra)
    if not token:
        return {"Set-Cookie": "session=; Path=/; Max-Age=0; {}"
                .format(flags)}
    return {"Set-Cookie": "session={}; Path=/; Max-Age=86400; {}"
            .format(token, flags)}


def _audit(conn, actor_id, action, tier="", paper_live="paper", details=None):
    try:
        conn.execute(
            "INSERT INTO audit_log (ts, actor_user_id, action, tier, paper_live, details_json)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (int(time.time()), actor_id, str(action), str(tier or ""),
             str(paper_live or "paper"), json.dumps(details or {})),
        )
        conn.commit()
    except Exception:
        pass


def _risk_event(conn, user_id, kind, reason, payload=None):
    try:
        conn.execute(
            "INSERT INTO risk_events (user_id, ts, kind, reason, order_payload_json)"
            " VALUES (?, ?, ?, ?, ?)",
            (int(user_id), int(time.time()), str(kind), str(reason),
             json.dumps(payload or {})),
        )
        conn.commit()
    except Exception:
        pass


# ---------------------------------------------------------------- fallback engines


def _fallback_risk_check(conn, user_id, order):
    """Minimal risk check when engines/risk_check.py is absent."""
    try:
        from core.risk import get_limits as _get_limits
        limits = _get_limits(conn, user_id)
    except Exception:
        limits = {"max_position_qty": 1000.0, "max_notional": 1000000.0,
                  "max_trades_per_hour": 20, "kill_switch": 0, "allowlist_json": "[]"}
    if int(limits.get("kill_switch") or 0):
        return False, "kill-switch engaged"
    try:
        qty = float(order.get("qty") or 0)
    except (TypeError, ValueError):
        return False, "invalid qty"
    if qty <= 0:
        return False, "qty must be > 0"
    try:
        price = float(order.get("price") or 0)
    except (TypeError, ValueError):
        price = 0.0
    # Risk-reducing orders (closing or trimming a position) are always
    # allowed. A throttle that blocks a flatten turns a risk control into a
    # trap: the book cannot be reduced exactly when that is the right action.
    reducing = False
    # estimate notional via price or latest quote/position
    notional = abs(qty) * price if price > 0 else 0.0
    if notional == 0:
        try:
            sym = order.get("symbol", "")
            q = conn.execute(
                "SELECT * FROM quotes_l1 WHERE symbol = ? ORDER BY ts DESC LIMIT 1",
                (sym,)).fetchone()
            if q is not None:
                qd = _row_to_dict(q)
                ref = float(qd.get("last") or qd.get("ask") or qd.get("bid") or 0)
                notional = abs(qty) * ref
        except Exception:
            pass
    try:
        if notional > float(limits.get("max_notional", 1e12)) and not reducing:
            return False, "notional exceeds max_notional"
    except Exception:
        pass
    try:
        pos = conn.execute(
            "SELECT * FROM positions WHERE user_id = ? AND symbol = ?",
            (int(user_id), order.get("symbol", ""))).fetchone()
        cur_qty = float(_row_to_dict(pos).get("qty", 0)) if pos else 0.0
        side = str(order.get("side", "buy")).lower()
        new_qty = cur_qty + (qty if side == "buy" else -qty)
        reducing = abs(new_qty) < abs(cur_qty)
        if not reducing and abs(new_qty) > float(limits.get("max_position_qty", 1e12)):
            return False, "position qty exceeds max_position_qty"
    except Exception:
        pass
    allow = limits.get("allowlist_json", "[]")
    try:
        lst = json.loads(allow) if isinstance(allow, str) else list(allow or [])
        if lst and order.get("symbol") not in lst:
            return False, "symbol not in allowlist"
    except Exception:
        pass
    try:
        max_tph = int(limits.get("max_trades_per_hour", 20))
        hour_ago = int(time.time()) - 3600
        n = conn.execute(
            "SELECT COUNT(*) AS c FROM orders WHERE user_id = ? AND created_at > ?",
            (int(user_id), hour_ago)).fetchone()
        cnt = int(n["c"]) if n is not None else 0
        if cnt >= max_tph and not reducing:
            return False, "max trades per hour exceeded"
    except Exception:
        pass
    return True, "ok"


def _engine_risk_check(conn, user_id, order, portfolio=None, limits=None):
    try:
        mod = __import__("engines.risk_check", fromlist=["check"])
        fn = getattr(mod, "check", None)
        if callable(fn):
            res = fn(order, portfolio or {}, limits or {})
            if isinstance(res, tuple) and len(res) == 2:
                return bool(res[0]), str(res[1])
            if isinstance(res, dict):
                return bool(res.get("allow", res.get("ok", False))), str(
                    res.get("reason", res.get("msg", "engine decision")))
            return bool(res), "engine decision"
    except Exception:
        pass
    return _fallback_risk_check(conn, user_id, order)


def _latest_price(conn, symbol, default=100.0):
    try:
        q = conn.execute("SELECT * FROM quotes_l1 WHERE symbol = ? ORDER BY ts DESC LIMIT 1",
                         (symbol,)).fetchone()
        if q is not None:
            qd = _row_to_dict(q)
            for k in ("last", "ask", "bid"):
                v = float(qd.get(k) or 0)
                if v > 0:
                    return v
    except Exception:
        pass
    try:
        c = conn.execute("SELECT * FROM candles_1m WHERE symbol = ? ORDER BY ts DESC LIMIT 1",
                         (symbol,)).fetchone()
        if c is not None:
            return float(_row_to_dict(c).get("close") or default)
    except Exception:
        pass
    return float(default)


def _latest_price_sourced(conn, symbol, default=100.0):
    """Latest price plus where it came from.

    Returns (price, "quote"|"candle"|"fallback"). Callers that fill an
    order must reject "fallback": a fabricated price is worse than no
    fill, because it books a loss or a gain that never happened.
    """
    sym = str(symbol or "").strip().upper()
    try:
        q = conn.execute("SELECT * FROM quotes_l1 WHERE symbol = ?"
                         " ORDER BY ts DESC LIMIT 1", (sym,)).fetchone()
        if q is not None:
            qd = _row_to_dict(q)
            for k in ("last", "ask", "bid"):
                v = float(qd.get(k) or 0)
                if v > 0:
                    return v, "quote"
    except Exception:
        pass
    try:
        c = conn.execute("SELECT * FROM candles_1m WHERE symbol = ?"
                         " ORDER BY ts DESC LIMIT 1", (sym,)).fetchone()
        if c is not None:
            v = float(_row_to_dict(c).get("close") or 0)
            if v > 0:
                return v, "candle"
    except Exception:
        pass
    return float(default), "fallback"


def _apply_paper_fill(conn, user_id, order_id, order):
    """Insert fill row + update position for a paper order. Returns fill dict.

    Routes through the real engines.paper.match when possible (slippage +
    tiered fees + short-capable avg-price bookkeeping), else a corrected
    built-in fallback. Both paths support short selling: negative position
    qty, direction-aware realized P&L, and avg re-basing on flip-through-zero.
    """
    symbol = order.get("symbol", "")
    side = str(order.get("side", "buy")).lower()
    try:
        qty = abs(float(order.get("qty") or 0))
    except (TypeError, ValueError):
        qty = 0.0
    otype = str(order.get("type", "market")).lower() or "market"
    price = order.get("price")
    try:
        price_f = float(price) if price is not None else 0.0
    except (TypeError, ValueError):
        price_f = 0.0

    # -- real engine first (paper matching: touch + slippage + fees)
    try:
        mod = __import__("engines.paper", fromlist=["match"])
        match = getattr(mod, "match", None)
        if callable(match):
            engine_order = dict(order)
            engine_order.update({
                "id": order_id, "symbol": symbol, "side": side,
                "qty": qty, "type": otype if otype in ("market", "limit", "stop") else "market",
                "price": price_f if price_f else (order.get("price")),
            })
            res = match(conn, int(user_id), engine_order)
            if isinstance(res, dict):
                out = {
                    "resting": not bool(res.get("filled")),
                    "filled": bool(res.get("filled")),
                    "price": res.get("price"),
                    "qty": qty,
                    "fee": res.get("fee", 0.0),
                    "ts": res.get("ts", int(time.time())),
                    "note": res.get("reason") if not res.get("filled") else "",
                }
                if res.get("fill_id") is not None:
                    out["id"] = res.get("fill_id")
                # Settle cash before returning. Without this the engine's
                # early return bypasses settlement and the debit never
                # reaches the accounts table.
                res_price = float(res.get("price") or 0.0)
                if res.get("filled") and res_price > 0:
                    acct = conn.execute(
                        "SELECT cash FROM accounts WHERE user_id = ?",
                        (int(user_id),)).fetchone()
                    cash = float(acct["cash"]) if acct is not None else 0.0
                    notional = qty * res_price
                    fee = float(res.get("fee", 0.0) or 0.0)
                    if side == "buy":
                        cash -= notional + fee
                    else:
                        cash += notional - fee
                    conn.execute(
                        "UPDATE accounts SET cash = ? WHERE user_id = ?",
                        (cash, int(user_id)))
                    out["cash_after"] = round(cash, 2)
                conn.commit()
                return out
    except Exception:
        pass

    # -- built-in fallback (same math, no engine import)
    if price_f <= 0 or otype == "market":
        ref, ref_src = _latest_price_sourced(conn, symbol)
        if otype == "market":
            # A market order must be filled at a real observed price.
            # The old code called _latest_price(conn, symbol), which
            # returns a hardcoded 100.0 when the symbol has no quote and
            # no candles. That silently filled 5,000oz of XAUUSD at
            # $100 against a $2,699 market and 5,000 of NICKEL at $100
            # against $15,931 -- manufacturing ~1.3M of fictional
            # realized loss on an account that never traded at those
            # prices. Inventing a price is never correct; refusing to
            # fill is.
            if ref_src == "fallback":
                raise ValueError(
                    "no market price for {}: symbol has no quote and no "
                    "candles, refusing to fill at an invented price".format(
                        symbol))
            price_f = ref
        elif price_f <= 0:
            price_f = ref
    # resting limit: not marketable -> stays open, no fill
    if otype == "limit" and price_f > 0:
        ref = _latest_price(conn, symbol)
        if (side == "buy" and price_f < ref) or (side == "sell" and price_f > ref):
            conn.commit()
            return {"resting": True, "price": price_f, "qty": 0,
                    "ts": int(time.time()), "note": "limit rests (not marketable)"}
    # slippage + fee (simple defaults)
    fee = abs(qty) * price_f * 0.0005  # 5 bps
    ts = int(time.time())
    cur = conn.execute(
        "INSERT INTO fills (order_id, user_id, symbol, side, qty, price, fee, ts)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (order_id, int(user_id), symbol, side,
         qty if side == "buy" else -qty, price_f, fee, ts))
    fill_id = cur.lastrowid
    # update position (avg-price bookkeeping)
    pos = conn.execute("SELECT * FROM positions WHERE user_id = ? AND symbol = ?",
                       (int(user_id), symbol)).fetchone()
    delta = qty if side == "buy" else -qty
    if pos is None:
        conn.execute(
            "INSERT INTO positions (user_id, symbol, qty, avg_price, realized_pnl, updated_at)"
            " VALUES (?, ?, ?, ?, 0, ?)",
            (int(user_id), symbol, delta, price_f, ts))
    else:
        pd = _row_to_dict(pos)
        old_qty = float(pd.get("qty") or 0)
        old_avg = float(pd.get("avg_price") or 0)
        new_qty = old_qty + delta
        rpnl = float(pd.get("realized_pnl") or 0)
        if old_qty != 0 and (old_qty > 0) != (delta > 0):
            closed = min(abs(old_qty), abs(delta))
            rpnl += closed * (price_f - old_avg) * (1 if old_qty > 0 else -1)
        if new_qty == 0:
            new_avg = 0.0
        elif (old_qty > 0) == (delta > 0) or old_qty == 0:
            new_avg = (abs(old_qty) * old_avg + abs(delta) * price_f) / abs(new_qty)
        else:
            # flip through zero (long -> short or short -> long): new basis
            new_avg = price_f
        conn.execute(
            "UPDATE positions SET qty = ?, avg_price = ?, realized_pnl = ?, updated_at = ?"
            " WHERE user_id = ? AND symbol = ?",
            (new_qty, new_avg, rpnl, ts, int(user_id), symbol))
    # -- cash settlement --------------------------------------------------
    # A fill moves cash: a buy spends notional + fee, a sell earns
    # notional - fee. Without this the balance never reflects trades and
    # the purchased asset is unusable, which is the failure this fixes.
    acct = conn.execute("SELECT cash FROM accounts WHERE user_id = ?",
                        (int(user_id),)).fetchone()
    cash = float(acct["cash"]) if acct is not None else 0.0
    notional = qty * price_f
    if side == "buy":
        cash -= notional + fee
    else:
        cash += notional - fee
    conn.execute("UPDATE accounts SET cash = ? WHERE user_id = ?",
                 (cash, int(user_id)))
    conn.execute("UPDATE orders SET status = 'filled' WHERE id = ?", (order_id,))
    conn.commit()
    return {"id": fill_id, "price": price_f, "qty": qty, "fee": fee, "ts": ts,
            "cash_after": round(cash, 2)}


def _preview_context(conn, symbol, limit=250):
    """Market context the preview is computed against.

    Returns (candles_oldest_first, quote_or_None). The quote is what the
    spread filter reads, so a preview that omitted it would silently skip
    the max_spread_bps gate the live path enforces -- a preview that
    cannot reproduce live behaviour is worse than no preview.
    """
    try:
        rows = conn.execute(
            "SELECT * FROM candles_1m WHERE symbol = ? ORDER BY ts DESC LIMIT ?",
            (symbol, int(limit))).fetchall()
    except Exception:
        rows = []
    candles = [_row_to_dict(r) for r in rows][::-1]
    quote = None
    try:
        r = conn.execute(
            "SELECT * FROM quotes_l1 WHERE symbol = ? ORDER BY ts DESC LIMIT 1",
            (symbol,)).fetchone()
        if r is not None:
            quote = _row_to_dict(r)
    except Exception:
        quote = None
    return candles, quote


def _signal_label(side):
    """Normalise the engine's side to the buy/sell/flat vocabulary the UI uses."""
    s = str(side or "").strip().lower()
    if s in ("buy", "long"):
        return "buy"
    if s in ("sell", "short"):
        return "sell"
    return "flat"


# How old a venue book may be and still count as live. Beyond this the
# scanner reports the symbol as having fewer venues rather than
# comparing a fresh price against a stale one.
ARB_MAX_QUOTE_AGE_S = 90


def _arbitrage_books(conn, symbols=None, max_age_s=None, allow_live=True):
    """Latest per-(symbol, venue) book: {symbol: {venue: book}}.

    Two sources, in order of preference:

    1. `venue_quotes`, when a row is fresh. Reading stored books keeps a
       scan from becoming a burst of outbound venue calls.
    2. `data.feeds.live_venue_books`, which polls on demand behind a
       short in-process cache.

    The second source is what makes the scanner work at all on a fresh
    deployment. It used to read only `venue_quotes`, which meant arbitrage
    was silently empty until the background feed loop happened to have
    run -- so a scan on a new database, or one started with venue polling
    switched off, reported "no opportunities" when the honest answer was
    "never looked". A scanner that cannot distinguish those two states
    reads as broken.

    Stale rows are excluded either way. A 40-minute-old venue quote
    next to a live Coinbase one would show as a 900-bps "dislocation"
    that vanished the instant you looked, which is the single most
    effective way to make an arbitrage scanner useless.
    """
    from data.venuebooks import VENUE_ROUTES
    now = int(time.time())
    age = int(max_age_s) if max_age_s else ARB_MAX_QUOTE_AGE_S
    wanted = None
    if symbols:
        wanted = {str(s or "").strip().upper() for s in symbols}
    out = {}
    try:
        rows = conn.execute(
            "SELECT vq.symbol, vq.venue, vq.ts, vq.bid, vq.ask, vq.bid_size,"
            " vq.ask_size, vq.last, vq.source FROM venue_quotes vq"
            " JOIN (SELECT symbol, venue, MAX(ts) AS mx FROM venue_quotes"
            "       GROUP BY symbol, venue) g"
            "   ON g.symbol = vq.symbol AND g.venue = vq.venue"
            "  AND g.mx = vq.ts").fetchall()
    except Exception:
        rows = []
    for r in rows:
        d = _row_to_dict(r)
        sym = str(d.get("symbol", "")).upper()
        if wanted and sym not in wanted:
            continue
        if sym not in VENUE_ROUTES:
            continue
        d["age_s"] = now - int(d.get("ts") or 0)
        if age > 0 and d["age_s"] > age:
            # Kept, and flagged, rather than dropped.

            # The default-risk literature finds arbitrage dislocations
            # *persist* on venues traders distrust, because the
            # arbitrageurs who could close them hesitate. So a gap that is
            # still there after the freshness window is not noise to be
            # swept away -- it is the case worth surfacing.

            # It is still never reported as an executable edge (see
            # cross_venue: stale books yield edge_bps=None). The
            # distinction that matters: "we cannot price this right now"
            # and "there is no opportunity" are different facts, and the
            # old code collapsed them into one empty table.
            d["stale"] = True
        out.setdefault(sym, {})[str(d.get("venue", ""))] = d

    if not allow_live:
        return out

    # Fetch whatever has no FRESH book, so a warm venue_quotes does not
    # trigger a redundant round of venue calls.
    #
    # "Fresh", not "present". Keeping stale rows (above) is right for the
    # persistence signal, but a symbol whose only rows are stale must not
    # count as satisfied -- doing so silently served 4.8-day-old prices as
    # though they were live, because the stale row suppressed the fetch.
    need = [s for s in (wanted or VENUE_ROUTES.keys())
            if not any(not b.get("stale") for b in (out.get(s) or {}).values())]
    if not need:
        return out
    try:
        from data.feeds import live_venue_books
        live = live_venue_books(need)
    except Exception:
        live = {}
    for sym, node in (live or {}).items():
        if wanted and sym not in wanted:
            continue
        # A live fetch must never override a stored book: the stored one
        # is the same venue's own quote and merging them would fabricate
        # a venue nobody published.
        out.setdefault(sym, {}).update(node)
    return out


def _arbitrage_partition(conn, books):
    """Split {symbol: {venue: book}} into crypto / fx / commodity buckets.

    The split comes from the `symbols` table rather than from the venue
    registry: `symbols.asset_type` is the same field the screener and the
    analysis engine already read, so a symbol cannot be a crypto pair to
    one page and an FX pair to the arbitrage scanner.

    A symbol with no row falls into "other" and is dropped. Inventing a
    class for it would feed a model an instrument it cannot price
    meaningfully.
    """
    out = {"crypto": {}, "fx": {}, "commodity": {}, "other": {}}
    if not books:
        return out
    known = {}
    try:
        for row in conn.execute("SELECT symbol, asset_type FROM symbols"):
            d = _row_to_dict(row)
            known[str(d.get("symbol", "")).upper()] = str(
                d.get("asset_type", "") or "").strip().lower()
    except Exception:
        return out
    for sym, node in books.items():
        bucket = out.get(known.get(sym, "other"))
        if bucket is None:
            bucket = out["other"]
        if bucket is not out["other"]:
            bucket[sym] = node
    return out


def _arbitrage_history(conn, symbols, limit=240):
    """{symbol: [closes...]} for the z-score on commodity spreads.

    Aligned by *timestamp*, not by row index: two contracts have their
    own candle sets, and pairing the 100th bar of one with the 100th of
    the other mixes times that are minutes apart. A gold/silver ratio
    computed from misaligned bars is a different, meaningless number.
    """
    out = {}
    wanted = {str(s or "").strip().upper() for s in (symbols or [])}
    if not wanted:
        return out
    series = {}
    for sym in sorted(wanted):
        try:
            rows = conn.execute(
                "SELECT ts, close FROM candles_1m WHERE symbol = ?"
                " ORDER BY ts DESC LIMIT ?", (sym, int(limit))).fetchall()
        except Exception:
            rows = []
        series[sym] = {int(r[0]): _f(r[1]) for r in rows if _f(r[1]) > 0}
    if len(series) < 2:
        return {}
    # Index every series onto the shared timestamps so each pair is
    # compared like-for-like.
    common = None
    for sym, points in series.items():
        keys = set(points.keys())
        common = keys if common is None else (common & keys)
    if not common or len(common) < 20:
        return {}
    stamps = sorted(common, reverse=True)[:int(limit)]
    for sym, points in series.items():
        out[sym] = [points[t] for t in stamps if t in points]
    return out


def _engine_arbitrage(conn, ud, asset_class="all", symbol="", min_edge_bps=None,
                      size=None):
    """Run the arbitrage scanner for a tier. Returns (payload dict).

    `asset_class` is one of crypto / fx / commodity / all. The models are
    dispatched per class because the *kind* of arbitrage differs: only
    crypto has two venues, only FX has a quote convention that makes a
    cross a multiplication, only commodity has correlated contracts
    worth a ratio. Running all four models over all three classes would
    produce mostly "no books" rows.
    """
    tier = str((ud or {}).get("tier", "Free"))
    want = str(asset_class or "all").strip().lower() or "all"
    payload = {"asset_class": want, "tier": tier, "generated_at": int(time.time()),
               "models": {}, "opportunities": [], "venues": []}
    try:
        from data.venuebooks import all_venues
        payload["venues"] = all_venues()
    except Exception:
        pass

    if want not in ("all", "crypto", "fx", "commodity"):
        payload["error"] = "asset_class must be crypto|fx|commodity|all"
        return payload

    books = _arbitrage_books(conn, symbols=[symbol] if symbol else None)

    # Partition by asset class before running models. Passing one flat
    # book set to all four models produced crypto cycles through EURUSD
    # and "cross-venue" on a pair with a single venue -- structurally
    # meaningless numbers that happened to be arithmetically computable.
    # The models are per-class because the *kind* of arbitrage differs.
    by_class = _arbitrage_partition(conn, books)

    rows = []
    from engines import arbitrage as _arb

    # symbol -> class, so a class filter can select from one flat pool.
    class_of = {}
    for cls, bucket in by_class.items():
        if cls == "other":
            continue
        for sym in bucket:
            class_of[sym] = cls
    def _in_scope(cls):
        return want == "all" or want == cls

    # Cross-venue arbitrage is not crypto-specific. It means "two venues
    # quote this instrument", and other venues may also quote it.
    # publish XAUTUSD. Restricting this to the crypto bucket left the
    # commodity page empty even when it had two real books.
    cross_books = {}
    for cls, bucket in by_class.items():
        if not _in_scope(cls):
            continue
        for sym, node in bucket.items():
            if len(node) >= 2:
                cross_books[sym] = node
    rows.extend(_arb.scan_crypto(sorted(cross_books.keys()), cross_books,
                                 size=size, attribute=True))

    if _in_scope("crypto"):
        crypto_syms = sorted(by_class["crypto"].keys())
        # Triangular cycles need venue-tagged books so each leg can be
        # costed against its own venue.
        rows.extend(_arb.scan_triangles(crypto_syms, by_class["crypto"]))
    if _in_scope("fx"):
        rows.extend(_arb.scan_fx(by_class["fx"]))
    if _in_scope("commodity"):
        hist = _arbitrage_history(conn, sorted(by_class["commodity"].keys()))
        rows.extend(_arb.scan_commodity(by_class["commodity"], history=hist))

    # Flat vs per-model counts, so a UI can label a section without
    # re-deriving the grouping.
    by_model = {}
    for r in rows:
        m = r.get("model", "?")
        by_model[m] = by_model.get(m, 0) + 1
    payload["models"] = by_model
    payload["scanned"] = len(rows)

    threshold = None
    if min_edge_bps is not None:
        try:
            threshold = float(min_edge_bps)
        except (TypeError, ValueError):
            threshold = None
    # `opportunities` keeps everything, priceable or not, so the UI can
    # explain *why* there is no edge rather than showing an empty table.
    payload["opportunities"] = rows

    # `profitable` is strictly edge > 0, always. An earlier version gated
    # this on `min_edge_bps` being absent-or-met and reported negative
    # edges as "net-positive", which put "2 net-positive" above a table
    # of two losing trades. A caller-supplied threshold can only narrow
    # this set further, never widen it.
    priced = []
    for r in rows:
        e = r.get("edge_bps")
        if e is None or e <= 0:
            continue
        if threshold is not None and e < threshold:
            continue
        priced.append(r)
    priced.sort(key=lambda r: -(r.get("edge_bps") or 0.0))

    # Attribution rollup: how many priced edges are one venue's book?
    #
    # Kept beside `profitable_count` rather than buried per-row, because
    # the failure this guards against is a scanner reporting a profitable
    # cross-venue edge that is really one venue quoting oddly -- see
    # engines.arbitrage.venue_attribution and Flowerday et al. (2026). A
    # headline count that hides this is the same bug with a summary on top.
    fragile = 0
    untested = 0
    for r in priced:
        attr = r.get("attribution") or {}
        if not attr.get("testable"):
            untested += 1
        elif attr.get("robust") is False:
            fragile += 1
    payload["profitable"] = priced
    payload["profitable_count"] = len(priced)
    payload["priced_count"] = sum(1 for r in rows if r.get("edge_bps") is not None)
    payload["attribution"] = {
        "priced": len(priced),
        "fragile": fragile,
        "untested": untested,
        "robust": len(priced) - fragile - untested if priced else 0,
        "note": ("fragile = the edge collapses when one venue is removed, so "
                 "it is that venue's book rather than a market dislocation. "
                 "untested = fewer than 3 venues, so attribution could not "
                 "run."),
    }
    return payload



def _engine_preview(conn, strategy_name, symbol, params):
    """Evaluate one strategy against stored candles and return its verdict.

    This is the *only* preview path. It goes through the same
    engines.signals.preview_signal entry point the backtester and the
    live board use, so there is no live/preview drift.

    It previously looked for a `preview` symbol that does not exist and
    then called the per-strategy functions with two arguments when they
    take three (candles, quote, params). The TypeError was swallowed by
    a bare `except Exception: pass`, so every strategy -- including
    VWAP Pullback -- fell through to a generic EMA9/EMA21 computation
    and reported it under that strategy's name. A tool that answers
    confidently from the wrong function is worse than a broken one.
    """
    params = params or {}
    candles, quote = _preview_context(conn, symbol)

    def wrap(res, source):
        res = res if isinstance(res, dict) else {}
        side = _signal_label(res.get("side"))
        out = {
            "signal": side,
            "side": res.get("side"),
            "qty": res.get("qty"),
            "reason": str(res.get("reason", "")),
            "source": source,
            "strategy": strategy_name,
            "symbol": symbol,
            "bars": len(candles),
        }
        if quote is not None:
            last = quote.get("last")
            bid, ask = quote.get("bid"), quote.get("ask")
            out["last"] = last
            out["bid"] = bid
            out["ask"] = ask
            try:
                if bid and ask and float(bid) > 0 and float(ask) > 0:
                    mid = (float(bid) + float(ask)) / 2.0
                    if mid > 0:
                        out["spread_bps"] = round((float(ask) - float(bid)) / mid * 10000.0, 2)
            except (TypeError, ValueError):
                pass
        if not out["bars"]:
            out["reason"] = "no candles stored for {}".format(symbol)
        return out

    try:
        from engines.signals import preview_signal
    except Exception as e:
        return wrap({"side": None, "reason": "signal engine unavailable: {}".format(e)},
                    "engine-unavailable")
    return wrap(preview_signal(strategy_name, candles, quote, params), "engine")


def _fallback_backtest(conn, strategy_name, symbol, params, from_ts=0, to_ts=0):
    try:
        q = "SELECT * FROM candles_1m WHERE symbol = ?"
        args = [symbol]
        if from_ts:
            q += " AND ts >= ?"
            args.append(int(from_ts))
        if to_ts:
            q += " AND ts <= ?"
            args.append(int(to_ts))
        # Same window the engine uses. It was hardcoded to 20000 here while
        # the engine said something else, which is how a "cap" ends up
        # enforced in one place and ignored in the other.
        try:
            from engines.backtest import BACKTEST_MAX_BARS
        except ImportError:
            BACKTEST_MAX_BARS = 259200
        q += " ORDER BY ts ASC LIMIT ?"
        args.append(BACKTEST_MAX_BARS)
        rows = conn.execute(q, args).fetchall()
        candles = [_row_to_dict(r) for r in rows]
    except Exception:
        candles = []
    closes = [float(c.get("close", 0)) for c in candles]
    equity = []
    cash = 10000.0
    pos = 0.0
    wins = 0
    losses = 0
    peak = cash
    max_dd = 0.0
    if len(closes) >= 22:
        for i in range(21, len(closes)):
            fast = sum(closes[i - 9:i]) / 9
            slow = sum(closes[i - 21:i]) / 21
            px = closes[i]
            if strategy_name == "manual":
                continue
            if fast > slow and pos <= 0:
                if pos < 0:
                    cash += abs(pos) * px
                    if px < closes[i - 1]:
                        wins += 1
                    else:
                        losses += 1
                    pos = 0.0
                if pos == 0 and cash > px:
                    q = cash * 0.95 / px
                    pos = q
                    cash -= q * px
            elif fast < slow and pos >= 0:
                if pos > 0:
                    cash += pos * px
                    if px > closes[i - 1]:
                        wins += 1
                    else:
                        losses += 1
                    pos = 0.0
            val = cash + pos * px
            equity.append({"ts": candles[i].get("ts", i), "v": round(val, 2)})
            peak = max(peak, val)
            if peak > 0:
                max_dd = min(max_dd, (val - peak) / peak)
    final = (cash + pos * (closes[-1] if closes else 0)) if closes else cash
    total_ret = (final - 10000.0) / 10000.0
    n_trades = wins + losses
    metrics = {
        "strategy": strategy_name,
        "symbol": symbol,
        "candles": len(closes),
        "final_value": round(final, 2),
        "total_return": round(total_ret, 4),
        "cagr": round(total_ret, 4),
        "sharpe": 0.0,
        "max_drawdown": round(max_dd, 4),
        "win_rate": round(wins / n_trades, 4) if n_trades else 0.0,
        "profit_factor": 1.0,
        "trades": n_trades,
        "avg_hold": 0.0,
    }
    # This fallback models no per-trade P&L -- it is a long/flat EMA proxy
    # that exists so the page is never empty when the engine is missing.
    # It reports no Sharpe (0.0 above) for the same reason, so it must not
    # carry a significance verdict either. An explicit refusal is the
    # honest answer; omitting the key entirely would leave a consumer
    # reading "no verdict" as "no problem found".
    metrics["significance"] = {
        "ok": False,
        "verdict": "not evaluable",
        "trades": 0,
        "dsr": None,
        "psr": None,
        "reasons": ["fallback engine: no per-trade P&L, so no edge test "
                    "is possible"],
    }
    try:
        from engines.backtest import coverage
        metrics["coverage"] = coverage(candles, from_ts, to_ts)
    except Exception:
        pass
    return metrics, equity


def _engine_backtest(conn, strategy_name, symbol, params, from_ts, to_ts):
    try:
        mod = __import__("engines.backtest", fromlist=["run"])
        fn = getattr(mod, "run", None)
        if callable(fn):
            res = fn(conn=conn, strategy=strategy_name, symbol=symbol,
                     params=params, from_ts=from_ts, to_ts=to_ts)
            if isinstance(res, dict):
                metrics = res.get("metrics", res)
                # Attach the significance verdict to the metrics dict the
                # API persists and returns. A backtest that reports a
                # Sharpe without saying whether that Sharpe survives
                # deflation is the exact failure engines/significance.py
                # was written to prevent, and this is where every
                # /api/backtests response comes from.
                sig_rep = res.get("significance")
                if isinstance(sig_rep, dict) and isinstance(metrics, dict):
                    metrics = dict(metrics)
                    metrics["significance"] = sig_rep
                cov = res.get("coverage")
                if isinstance(cov, dict) and isinstance(metrics, dict):
                    metrics["coverage"] = cov
                return metrics, res.get("equity", [])
            if isinstance(res, tuple) and len(res) == 2:
                return res[0], res[1]
    except Exception:
        pass
    return _fallback_backtest(conn, strategy_name, symbol, params,
                              from_ts, to_ts)


# ---------------------------------------------------------------- status service


def _candle_row_total(conn):
    """Total candles_1m rows, via the summary when it is trustworthy.

    The summary is a GROUP BY over the same table, so SUM(candle_rows) is
    exactly COUNT(*) -- but it costs three row reads instead of 1.5M. If the
    summary is missing or flagged stale (a bulk import since the last build)
    we fall back to the real count rather than report a stale number.
    """
    try:
        row = conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(candle_rows),0) total,"
            " COALESCE(SUM(stale),0) stale FROM symbol_volume").fetchone()
        if row is not None and int(row["n"] or 0) > 0 and int(row["stale"] or 0) == 0:
            return int(row["total"] or 0)
    except Exception:
        pass
    try:
        return int(conn.execute("SELECT COUNT(*) FROM candles_1m").fetchone()[0])
    except Exception:
        return -1


def _status_payload(conn):
    """Verbose service snapshot: uptime, table counts, feed freshness."""
    now = int(time.time())
    out = {"ok": True, "service": "mafutani",
           "name": "Mafutani Consolidation Trading Application",
           "version": "1.1.0", "time": now,
           "uptime_s": int(now - _BOOT_TS), "tables": {}, "feeds": []}
    # candles_1m is excluded from the naive COUNT(*) loop: it holds ~1.5M
    # rows, and counting them costs ~4.5s on this filesystem. Its count is
    # taken from the materialised summary instead (below), which is exact
    # whenever the summary is fresh.
    for t in ("users", "orders", "fills", "positions", "backtests",
              "quotes_l1", "risk_events", "audit_log", "journal"):
        try:
            r = conn.execute("SELECT COUNT(*) FROM {}".format(t)).fetchone()
            out["tables"][t] = int(r[0]) if r else 0
        except Exception:
            out["tables"][t] = -1
    out["tables"]["candles_1m"] = _candle_row_total(conn)
    try:
        syms = [r[0] for r in conn.execute(
            "SELECT symbol FROM symbols WHERE enabled = 1 ORDER BY symbol").fetchall()]
    except Exception:
        syms = []
    out["symbols"] = syms
    # Per-symbol candle counts come from the materialised summary: a
    # COUNT(*) per symbol visits every one of the 1.5M rows and made this
    # endpoint take ~10s. MAX(ts) is an O(1) index seek on (symbol, ts).
    candle_counts = {}
    try:
        for r in conn.execute(
                "SELECT symbol, candle_rows FROM symbol_volume WHERE stale = 0"):
            candle_counts[str(r["symbol"])] = int(r["candle_rows"] or 0)
    except Exception:
        candle_counts = {}
    for s in syms:
        try:
            q = conn.execute("SELECT ts, last, source FROM quotes_l1 WHERE symbol = ?"
                             " ORDER BY ts DESC LIMIT 1", (s,)).fetchone()
            c = conn.execute("SELECT MAX(ts) FROM candles_1m WHERE symbol = ?",
                             (s,)).fetchone()
            qd = _row_to_dict(q) if q else {}
            out["feeds"].append({
                "symbol": s,
                "quote_ts": int(qd.get("ts") or 0),
                "quote_age_s": now - int(qd.get("ts") or now),
                "last": float(qd.get("last") or 0),
                # 'synthetic' or the venue that produced the book. A caller
                # that cares whether a price is real can now tell.
                "source": str(qd.get("source") or "synthetic"),
                "candles": candle_counts.get(s, 0),
                "candles_ts": int(c[0] or 0) if c else 0,
            })
        except Exception:
            continue
    # Feed provenance roll-up: how many symbols are quoting a real venue
    # book versus a generated tick.
    try:
        real = sum(1 for f in out["feeds"] if f.get("source") != "synthetic")
        out["feeds_real"] = real
        out["feeds_synthetic"] = len(out["feeds"]) - real
    except Exception:
        pass
    try:
        ks = conn.execute("SELECT COUNT(*) FROM risk_limits WHERE kill_switch = 1").fetchone()
        out["kill_switches"] = int(ks[0]) if ks else 0
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- Router


def _live_allowed(ud):
    """(allowed, reason) for live trading, checked from first principles.

    Every live path re-derives this rather than trusting a flag stored
    earlier: the env can change, the tier can be downgraded, and a
    cached "live is fine" is exactly the thing that must not be trusted
    with real money.
    """
    import os as _os
    if _os.environ.get("LIVE_TRADING_ENABLED", "0") != "1":
        return False, "live trading disabled on this host"
    try:
        from core.tiers import require_live
        require_live((ud or {}).get("tier", "Free"))
    except PermissionError as e:
        return False, str(e)
    except ImportError:
        # Fail closed: a missing tier module must not wave anyone through.
        return False, "live trading unavailable: tier check failed"
    try:
        from brokers import live_trading_enabled
        if not live_trading_enabled():
            return False, "live trading disabled by broker configuration"
    except ImportError:
        return False, "live trading unavailable: broker layer not loaded"
    return True, ""


def _make_agent_executor(conn, ud, mode):
    """Build the callable that lets an armed agent place an order.

    Returns a function taking a Proposal and returning an order id. It
    is the *only* path from an agent to the book, and it routes through
    the same risk check and fill logic a human click uses -- an agent
    gets no privileged route.
    """
    def _exec(proposal):
        return _dispatch_order(conn, ud, proposal, mode)
    return _exec


def _dispatch_order(conn, ud, proposal, mode):
    """Place one order for an agent. Returns {ok, id, error}.

    Mirrors the validation and risk gate of _order_create. It is a
    separate function rather than a call into the HTTP handler because
    an agent has no request to come in on.
    """
    symbol = str(getattr(proposal, "symbol", "") or "").strip().upper()
    side = str(getattr(proposal, "side", "") or "").strip().lower()
    try:
        qty = float(getattr(proposal, "qty", 0) or 0)
    except (TypeError, ValueError):
        return {"ok": False, "error": "qty must be numeric"}
    if not symbol:
        return {"ok": False, "error": "symbol required"}
    if side not in ("buy", "sell"):
        return {"ok": False, "error": "side must be buy|sell"}
    if qty <= 0:
        return {"ok": False, "error": "qty must be > 0"}
    order = {"symbol": symbol, "side": side, "qty": qty, "type": "market",
             "price": None, "mode": mode}
    allow, reason = _engine_risk_check(conn, ud["id"], order)
    if not allow:
        _risk_event(conn, ud["id"], "agent_order_reject", reason, order)
        return {"ok": False, "error": "risk reject: {}".format(reason)}
    import secrets as _s
    cur = conn.execute(
        "INSERT INTO orders (user_id, symbol, side, type, qty, status, mode,"
        " client_order_id) VALUES (?, ?, ?, 'market', ?, 'open', ?, ?)",
        (ud["id"], symbol, side, qty, mode, _s.token_hex(8)))
    oid = cur.lastrowid
    conn.commit()
    try:
        _apply_paper_fill(conn, ud["id"], oid, order)
    except Exception as e:
        conn.execute("UPDATE orders SET status = 'rejected' WHERE id = ?", (oid,))
        conn.commit()
        _risk_event(conn, ud["id"], "agent_fill_error", str(e), order)
        return {"ok": False, "error": "fill failed: {}".format(e)}
    _audit(conn, ud["id"], "agent.order", ud.get("tier", ""), mode,
           {"order_id": oid, "order": order,
            "agent": getattr(proposal, "agent_id", "")})
    return {"ok": True, "id": oid}


def _validate_peer_url(peer):
    """Validate a peer URL before an admin triggers a sync pull.

    Returns (ok, reason). Restricts the scheme to http/https, requires a
    hostname, and — unless the operator explicitly opts in via
    MAFUTANI_SYNC_ALLOW_PRIVATE=1 — refuses loopback/link-local/private
    targets to reduce SSRF exposure. An optional allowlist
    (MAFUTANI_SYNC_PEER_ALLOWLIST, comma-separated hosts) further restricts
    the destination when set. Peers are still treated as untrusted.
    """
    import os
    import ipaddress
    import urllib.parse
    try:
        p = urllib.parse.urlsplit(str(peer or "").strip())
    except Exception:
        return False, "invalid peer URL"
    if p.scheme not in ("http", "https"):
        return False, "peer URL must be http(s)"
    if not p.hostname:
        return False, "peer URL requires a host"
    host = p.hostname.lower()
    allowlist = os.environ.get("MAFUTANI_SYNC_PEER_ALLOWLIST") or ""
    if allowlist:
        allowed = {x.strip().lower() for x in allowlist.split(",") if x.strip()}
        if host not in allowed:
            return False, "peer host not in MAFUTANI_SYNC_PEER_ALLOWLIST"
    # Resolve the host to an IP and block private/loopback/link-local unless
    # the operator has explicitly opted in. DNS failure is treated as blocked.
    try:
        import socket
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return False, "peer host could not be resolved"
    if os.environ.get("MAFUTANI_SYNC_ALLOW_PRIVATE") != "1":
        for info in infos:
            try:
                ip = ipaddress.ip_address(info[4][0])
            except Exception:
                continue
            if (ip.is_loopback or ip.is_private or ip.is_link_local
                    or ip.is_reserved or ip.is_multicast):
                return False, "peer resolves to a non-public address (set MAFUTANI_SYNC_ALLOW_PRIVATE=1 to override)"
    return True, ""


class Router:
    """Route http.server handler requests. dispatch(handler) -> bool."""

    def dispatch(self, handler):
        try:
            method = (handler.command or "").upper()
            raw_path = handler.path or "/"
            parsed = urllib.parse.urlparse(raw_path)
            path = parsed.path or "/"
            qs = urllib.parse.parse_qs(parsed.query or "")
        except Exception:
            return False
        conn = _db_connect()
        try:
            return self._route(conn, handler, method, path, qs)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    # -- routing table -------------------------------------------------
    def _route(self, conn, h, method, path, qs):
        if path.startswith("/api/"):
            return self._route_api(conn, h, method, path, qs)
        return False

    def _route_api(self, conn, h, method, path, qs):
        # service status (public: ops-friendly, no sensitive data)
        if path == "/api/status" and method == "GET":
            return self._status(conn, h)
        # market news (free public RSS, cached)
        if path == "/api/news" and method == "GET":
            return self._news(conn, h, qs)
        # auth
        if path == "/api/auth/signup" and method == "POST":
            return self._signup(conn, h)
        if path == "/api/auth/login" and method == "POST":
            return self._login(conn, h)
        if path == "/api/auth/logout" and method == "POST":
            return self._logout(conn, h)
        if path == "/api/auth/2fa" and method == "GET":
            return self._auth_totp(conn, h)
        if path == "/api/auth/2fa/setup" and method == "POST":
            return self._auth_totp(conn, h, action="setup")
        if path == "/api/auth/2fa/enable" and method == "POST":
            return self._auth_totp(conn, h, action="enable")
        if path == "/api/auth/2fa/disable" and method == "POST":
            return self._auth_totp(conn, h, action="disable")
        if path == "/api/chains" and method == "GET":
            return self._chains(h)
        # Mafutani Chain (MFT) + locale/policies/payments
        if path == "/api/policies" and method == "GET":
            return self._policies(h)
        if path == "/api/i18n" and method == "GET":
            return self._i18n_info(h, qs)
        if path == "/api/i18n/messages" and method == "GET":
            return self._i18n_messages(h, qs)
        if path == "/api/chain/info" and method == "GET":
            return self._mft_info(h)
        if path == "/api/chain/blocks" and method == "GET":
            return self._mft_blocks(h, qs)
        if path == "/api/chain/balance" and method == "GET":
            return self._mft_balance(h, qs)
        if path == "/api/chain/wallet" and method == "GET":
            return self._mft_wallet_info(conn, h)
        if path == "/api/chain/wallet" and method == "POST":
            return self._mft_wallet_create(conn, h)
        if path == "/api/chain/mine" and method == "POST":
            return self._mft_mine(conn, h)
        if path == "/api/chain/send" and method == "POST":
            return self._mft_send(conn, h)
        # CommCoin/MFT -> M-Pesa (Daraja) off-ramp (user-facing, controlled)
        if path == "/api/offramp/mpesa/info" and method == "GET":
            return self._offramp_mpesa_info(conn, h)
        if path == "/api/offramp/mpesa" and method == "GET":
            return self._offramp_mpesa_list(conn, h, qs)
        if path == "/api/offramp/mpesa" and method == "POST":
            return self._offramp_mpesa_create(conn, h)
        if path == "/api/offramp/mpesa/callback" and method == "POST":
            return self._offramp_mpesa_callback(h)
        if path == "/api/admin/offramp/mpesa/callbacks" and method == "GET":
            return self._admin_offramp_mpesa_callbacks(conn, h, qs)
        if path == "/api/admin/readiness" and method == "GET":
            return self._admin_readiness(conn, h)
        if path == "/api/admin/settings" and method == "GET":
            return self._admin_settings_get(conn, h)
        if path == "/api/admin/settings" and method == "POST":
            return self._admin_settings_post(conn, h)
        if path == "/api/admin/external_refs" and method == "GET":
            return self._admin_external_refs(conn, h)
        if path == "/api/admin/external_refs/check" and method == "POST":
            return self._admin_external_refs_check(conn, h)
        if path == "/api/admin/offramp/mpesa" and method == "GET":
            return self._admin_offramp_mpesa_list(conn, h, qs)
        if path.startswith("/api/admin/offramp/mpesa/") and method == "POST":
            return self._admin_offramp_mpesa_action(conn, h, path)
        if path == "/api/admin/daraja/status" and method == "GET":
            return self._daraja_status(conn, h)
        if path == "/api/admin/daraja/withdraw" and method == "POST":
            return self._daraja_withdraw(conn, h)
        # Merkle / node / compositor (Wayland-like desktop)
        if path == "/api/chain/proof/tx" and method == "GET":
            return self._mft_proof_tx(h, qs)
        if path == "/api/chain/commitment" and method == "GET":
            return self._mft_commitment(h, qs)
        # PiNet / node / sync (SBC-friendly block capture; stdlib only)
        if path == "/api/node/pinet" and method == "GET":
            return self._pinet_status(h)
        if path == "/api/node/pinet/capture" and method == "POST":
            return self._pinet_capture(conn, h)
        if path == "/api/node/mempool" and method == "GET":
            return self._node_mempool(h, qs)
        if path == "/api/node/tx/submit" and method == "POST":
            return self._node_tx_submit(conn, h)
        if path == "/api/node/sync/pull" and method == "POST":
            return self._node_sync_pull(conn, h)
        if path == "/api/chain/export" and method == "GET":
            return self._chain_export(h, qs)
        if path == "/api/chain/import" and method == "POST":
            return self._chain_import(conn, h)
        if path == "/api/chain/headers" and method == "GET":
            return self._chain_headers(h, qs)
        if path == "/api/chain/proof/verify" and method == "POST":
            return self._chain_proof_verify(h)
        if path == "/api/kyc/me" and method == "GET":
            return self._kyc_me(conn, h)
        if path == "/api/kyc/me" and method == "POST":
            return self._kyc_submit(conn, h)
        if path == "/api/admin/kyc" and method == "GET":
            return self._admin_kyc_list(conn, h, qs)
        if path.startswith("/api/admin/kyc/") and method == "POST":
            return self._admin_kyc_review(conn, h, path)
        if path == "/api/node/status" and method == "GET":
            return self._pinet_status(h)
        if path == "/api/compositor" and method == "GET":
            return self._compositor_state(h)
        if path == "/api/compositor/action" and method == "POST":
            return self._compositor_action(conn, h)
        if path == "/api/markets" and method == "GET":
            return self._markets(conn, h, qs)
        if path == "/api/me/entitlements" and method == "GET":
            return self._entitlements(conn, h)
        # market data
        if path == "/api/symbols" and method == "GET":
            return self._symbols(conn, h)
        if path == "/api/quote" and method == "GET":
            return self._quote(conn, h, qs)
        if path == "/api/quotes" and method == "GET":
            return self._quotes_all(conn, h, qs)
        if path == "/api/allocation" and method == "GET":
            return self._allocation(conn, h, qs)
        if path == "/api/candles" and method == "GET":
            return self._candles(conn, h, qs)
        # long memory: 1..30 year history reads + 30y forward inference
        if path == "/api/history" and method == "GET":
            return self._history(conn, h, qs)
        if path == "/api/inference/longterm" and method == "GET":
            return self._inference_longterm(conn, h, qs)
        if path == "/api/screener" and method == "GET":
            return self._screener(conn, h, qs)
        if path == "/api/universe" and method == "GET":
            return self._universe(conn, h, qs)
        if path == "/api/bases" and method == "GET":
            return self._bases(conn, h, qs)
        if path == "/api/exchanges" and method == "GET":
            return self._exchanges(conn, h)
        if path == "/api/analysis" and method == "GET":
            return self._analysis(conn, h, qs)
        if path == "/api/anomalies" and method == "GET":
            return self._anomalies(conn, h, qs)
        if path == "/api/chart_context" and method == "GET":
            return self._chart_context(conn, h, qs)
        if path == "/api/chart_position" and method == "GET":
            return self._chart_position(conn, h, qs)
        # arbitrage scanner (crypto / fx / commodity). Auth + tier gated.
        if path == "/api/arbitrage" and method == "GET":
            return self._arbitrage(conn, h, qs)
        if path == "/api/arbitrage/venues" and method == "GET":
            return self._arbitrage_venues(conn, h)
        # watchlists
        if path == "/api/watchlists" and method == "GET":
            return self._wl_list(conn, h)
        if path == "/api/watchlists" and method == "POST":
            return self._wl_create(conn, h)
        if path.startswith("/api/watchlists/") and method == "DELETE":
            return self._wl_delete(conn, h, path)
        # strategies / signals
        if path == "/api/strategies" and method == "GET":
            return self._strategies(conn, h)
        if path == "/api/signals/preview" and method == "POST":
            return self._signals_preview(conn, h)
        if path == "/api/macro" and method == "GET":
            return self._macro(conn, h, qs)
        if path == "/api/macro/series" and method == "GET":
            return self._macro_series(conn, h, qs)
        if path == "/api/macro/fetch" and method == "POST":
            return self._macro_fetch(conn, h)
        # CFTC Commitments of Traders
        if path == "/api/cot" and method == "GET":
            return self._cot_markets(conn, h, qs)
        if path == "/api/cot/contract" and method == "GET":
            return self._cot_contract(conn, h, qs)
        if path == "/api/cot/history" and method == "GET":
            return self._cot_history(conn, h, qs)
        if path == "/api/cot/sync" and method == "POST":
            return self._cot_sync(conn, h)
        # openterminal
        if path == "/api/terminal/command" and method == "POST":
            return self._terminal_command(conn, h)
        # tick stream gateway (edge node)
        if path == "/api/stream/status" and method == "GET":
            return self._stream_status(conn, h)
        if path == "/api/payments/route" and method == "POST":
            return self._payment_route(conn, h)
        if path == "/api/payments/create" and method == "POST":
            return self._payment_create(conn, h)
        if path.startswith("/api/payments/") and method == "GET":
            return self._payment_status(conn, h, path)
        if path == "/api/banking/tenants" and method == "POST":
            return self._banking_tenant_create(conn, h)
        if path == "/api/banking/compliance" and method == "POST":
            return self._banking_compliance(conn, h)
        if path == "/api/banking/reconcile" and method == "POST":
            return self._banking_reconcile(conn, h)
        if path == "/api/banking/audit" and method == "GET":
            return self._banking_audit(conn, h)
        if path == "/api/iot/devices" and method == "POST":
            return self._iot_register(conn, h)
        if path == "/api/iot/telemetry" and method == "POST":
            return self._iot_telemetry(conn, h)
        if path == "/api/iot/attest" and method == "POST":
            return self._iot_attest(conn, h)
        if path == "/api/stream/replay" and method == "POST":
            return self._stream_replay(conn, h)
        if path == "/api/stream/checkpoints" and method == "POST":
            return self._stream_checkpoints(conn, h)
        # PiNet cluster (SBC-first, cross-device micro-block share mining)
        if path == "/api/node/cluster/status" and method == "GET":
            return self._cluster_status(h)
        if path == "/api/node/cluster/enroll" and method == "POST":
            return self._cluster_enroll(conn, h)
        if path == "/api/node/cluster/job" and method == "GET":
            return self._cluster_job(conn, h)
        if path == "/api/node/cluster/share" and method == "POST":
            return self._cluster_share(conn, h)
        if path == "/api/node/cluster/report" and method == "POST":
            return self._cluster_report(h)
        if path == "/api/node/cluster/start" and method == "POST":
            return self._cluster_control(conn, h, "start")
        if path == "/api/node/cluster/stop" and method == "POST":
            return self._cluster_control(conn, h, "stop")
        if path == "/api/node/cluster/invites" and method == "POST":
            return self._cluster_invite_create(conn, h)
        if path == "/api/node/cluster/invites" and method == "GET":
            return self._cluster_invites_list(conn, h)
        if path == "/api/node/cluster/redeem" and method == "POST":
            return self._cluster_redeem(conn, h)
        if path == "/api/node/cluster/rewards" and method == "GET":
            return self._cluster_rewards(h)
        if path == "/api/node/cluster/token/revoke" and method == "POST":
            return self._cluster_token_revoke(conn, h)
        # referrals (every tier can invite; MFT commission ledger)
        if path == "/api/referrals/me" and method == "GET":
            return self._referrals_me(conn, h)
        if path == "/api/admin/referrals" and method == "GET":
            return self._referrals_admin_list(conn, h)
        if path.startswith("/api/admin/referrals/") and method == "POST":
            return self._referrals_admin_settle(conn, h, path)
        # MFT faucet (operator-funded; off unless configured)
        if path == "/api/faucet" and method == "GET":
            return self._faucet_status(conn, h, qs)
        if path == "/api/faucet/claim" and method == "POST":
            return self._faucet_claim(conn, h)
        if path == "/api/admin/faucet/wallet" and method == "POST":
            return self._faucet_wallet_create(conn, h)
        if path == "/api/admin/faucet/claims" and method == "GET":
            return self._faucet_claims_list(conn, h)
        # securities & accounting (Kenyan capital-markets workflow layer)
        if path == "/api/securities/overview" and method == "GET":
            return self._securities_overview(h)
        if path == "/api/securities/cds/accounts" and method == "GET":
            return self._securities_cds_list(h, qs)
        if path == "/api/securities/cds/accounts" and method == "POST":
            return self._securities_cds_create(conn, h)
        if path == "/api/securities/orders" and method == "GET":
            return self._securities_orders_list(conn, h, qs)
        if path == "/api/securities/orders" and method == "POST":
            return self._securities_order_place(conn, h)
        if path.startswith("/api/securities/orders/") and \
                path.endswith("/state") and method == "POST":
            return self._securities_order_state(conn, h, path)
        if path == "/api/securities/settlements" and method == "GET":
            return self._securities_settlements(conn, h, qs)
        if path.startswith("/api/securities/settlements/") and \
                method == "POST":
            return self._securities_settle(conn, h, path)
        if path == "/api/securities/corporate_actions" and method == "GET":
            return self._securities_ca_list(h, qs)
        if path == "/api/securities/corporate_actions" and method == "POST":
            return self._securities_ca_create(conn, h)
        if path == "/api/securities/treasury/price" and method == "GET":
            return self._securities_treasury_price(h, qs)
        if path == "/api/securities/accounting/overview" and method == "GET":
            return self._securities_accounting_overview(conn, h, qs)
        if path == "/api/securities/accounting/invoices" and method == "GET":
            return self._securities_invoices_list(conn, h)
        if path == "/api/securities/accounting/invoices" and method == "POST":
            return self._securities_invoice_create(conn, h)
        if path == "/api/securities/accounting/receipts" and method == "GET":
            return self._securities_receipts_list(conn, h)
        if path == "/api/securities/accounting/receipts" and method == "POST":
            return self._securities_receipt_create(conn, h)
        if path.startswith("/api/securities/accounting/ledger/") and \
                method == "GET":
            return self._securities_ledger(conn, h, path)
        if path.startswith("/api/securities/accounting/reports/") and \
                method == "GET":
            return self._securities_report(conn, h, path)
        if path.startswith("/api/securities/documents/") and \
                method == "GET":
            return self._securities_document(conn, h, qs, path)
        # broker layer
        if path == "/api/brokers" and method == "GET":
            return self._brokers_list(conn, h)
        if path == "/api/brokers/command" and method == "POST":
            return self._broker_command(conn, h)
        # backtests
        if path == "/api/backtests" and method == "POST":
            return self._bt_create(conn, h)
        if path == "/api/backtests/validate" and method == "POST":
            return self._bt_validate(conn, h)
        if path == "/api/backtests" and method == "GET":
            return self._bt_list(conn, h, qs)
        if path.startswith("/api/backtests/") and method == "GET":
            return self._bt_get(conn, h, path)
        # orders / portfolio
        if path == "/api/orders" and method == "POST":
            return self._order_create(conn, h)
        if path == "/api/orders" and method == "GET":
            return self._order_list(conn, h, qs)
        if path.startswith("/api/orders/") and method == "DELETE":
            return self._order_cancel(conn, h, path)
        if path == "/api/positions/flatten" and method == "POST":
            return self._flatten(conn, h)
        if path == "/api/portfolio" and method == "GET":
            return self._portfolio(conn, h)
        # risk
        if path == "/api/risk" and method == "GET":
            return self._risk_get(conn, h)
        if path == "/api/risk" and method == "POST":
            return self._risk_set(conn, h)
        # agents (agentic trading)
        if path == "/api/agents" and method == "GET":
            return self._agents_list(conn, h)
        if path == "/api/agents" and method == "POST":
            return self._agent_create(conn, h)
        if path == "/api/agents/tick" and method == "POST":
            return self._agent_tick(conn, h)
        if path.startswith("/api/agents/") and method == "POST":
            return self._agent_action(conn, h, path)
        # journal
        if path == "/api/journal" and method == "GET":
            return self._journal_list(conn, h)
        if path == "/api/journal" and method == "POST":
            return self._journal_add(conn, h)
        # admin
        if path == "/api/admin/overview" and method == "GET":
            return self._admin_overview(conn, h)
        if path == "/api/admin/users" and method == "GET":
            return self._admin_users(conn, h)
        if path == "/api/admin/audit" and method == "GET":
            return self._admin_audit(conn, h, qs)
        if path == "/api/admin/audit.csv" and method == "GET":
            return self._admin_audit_csv(conn, h, qs)
        # Admin write paths. Both columns (users.disabled, symbols.enabled)
        # have been read by the enforcement queries since the schema landed,
        # but nothing could ever set them, so RFF-005's "admin can disable
        # symbol/user" was unreachable.
        if path.startswith("/api/admin/users/") and path.endswith("/disable") \
                and method == "POST":
            return self._admin_user_disable(conn, h, path)
        if path.startswith("/api/admin/symbols/") and path.endswith("/disable") \
                and method == "POST":
            return self._admin_symbol_disable(conn, h, path)
        # Minima funding ledger removed; CommCoin/MFT + M-Pesa (Daraja) off-ramp is primary.
        _err(h, "not found: {} {}".format(method, path), 404)
        return True

    # -- 2FA (TOTP) -----------------------------------------------------
    def _auth_totp(self, conn, h, action=None):
        """GET  /api/auth/2fa  -> status
        POST /api/auth/2fa/setup    -> secret + otpauth URI (once)
        POST /api/auth/2fa/enable   {code} -> verifies, flips on
        POST /api/auth/2fa/disable  {code} -> verifies, flips off"""
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        try:
            from core import authz as az
        except Exception:
            return _err(h, "2FA unavailable", 503)
        if action is None:
            return _send_json(h, {
                "enabled": int(ud.get("totp_enabled") or 0) == 1,
                "recovery_left": len(_safe_json(ud.get("recovery_codes", "[]"))),
            })
        if not self._require_csrf(conn, h, sess):
            return True
        if action == "setup":
            secret = az.new_totp_secret()
            conn.execute("UPDATE users SET totp_secret = ?, totp_enabled = 0"
                         " WHERE id = ?", (secret, ud["id"]))
            conn.commit()
            _audit(conn, ud["id"], "auth.2fa_setup", ud.get("tier", ""), "paper", {})
            return _send_json(h, {
                "secret": secret,
                "otpauth_uri": az.otpauth_url(secret, ud.get("email", "")),
                "digits": az.TOTP_DIGITS, "period": az.TOTP_STEP,
            })
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        code = str((data or {}).get("code", "")).strip()
        if action == "enable":
            if not az.verify_totp(ud.get("totp_secret", ""), code):
                return _err(h, "invalid code", 400)
            codes = az.new_recovery_codes()
            conn.execute(
                "UPDATE users SET totp_enabled = 1, recovery_codes = ? WHERE id = ?",
                (_dump_json(codes), ud["id"]))
            conn.commit()
            _audit(conn, ud["id"], "auth.2fa_enabled", ud.get("tier", ""), "paper", {})
            return _send_json(h, {"enabled": True, "recovery_codes": codes})
        if action == "disable":
            if int(ud.get("totp_enabled") or 0):
                matched, _rem = az.verify_recovery_code(
                    ud.get("recovery_codes", "[]"), code)
                if not az.verify_totp(ud.get("totp_secret", ""), code) and not matched:
                    return _err(h, "invalid code", 400)
            conn.execute("UPDATE users SET totp_enabled = 0, totp_secret = '',"
                         " recovery_codes = '[]' WHERE id = ?", (ud["id"],))
            conn.commit()
            _audit(conn, ud["id"], "auth.2fa_disabled", ud.get("tier", ""), "paper", {})
            return _send_json(h, {"enabled": False})
        return _err(h, "unknown 2FA action", 404)

    # -- wallet chain registry ------------------------------------------
    def _chains(self, h):
        """Supported EVM chains and their USD₮ contract addresses.

        Public, unauthenticated and static: chain ids, display names, block
        explorer links and token contract addresses. It contains no
        credentials and no RPC endpoint, because the browser reads on-chain
        state through the user's own wallet provider -- this server never
        sees a key and never relays anyone else's traffic.

        Served from data.chains so the contract addresses have exactly one
        home. A copy in JavaScript is a copy that goes stale.
        """
        try:
            from data.chains import list_chains
        except Exception as e:
            return _err(h, "chain registry unavailable: {}".format(e), 503)
        return _send_json(h, {
            "chains": list_chains(),
            "token": "USDT",
            "read_only": True,
            "notes": (
                "Read-only. The server holds no keys and cannot sign or "
                "send. Balances are read via the connected wallet's own "
                "provider, and decimals() is read from the contract rather "
                "than assumed (it is 6 on Ethereum but 18 on BNB Chain)."),
        })

    # -- global markets config -----------------------------------------
    def _markets(self, conn, h, qs):
        """Global markets: region config + live session status per region
        + venue counts drawn from the DB."""
        try:
            from core.markets import all_markets, market_hours, region_for_venue
        except Exception as e:
            return _err(h, "markets config unavailable: {}".format(e), 503)
        try:
            venues = []
            counts = {}
            try:
                rows = conn.execute("SELECT code, name, type, asset_classes,"
                                    " region, currency, tz FROM exchanges"
                                    " ORDER BY code").fetchall()
                for r in rows:
                    d = _row_to_dict(r)
                    rc = region_for_venue(d.get("code", ""), d.get("region", ""))
                    if rc:
                        counts[rc] = counts.get(rc, 0) + 1
                    venues.append({
                        "code": d.get("code"), "name": d.get("name", ""),
                        "type": d.get("type", ""), "region": rc,
                        "asset_classes": [x for x in
                                          str(d.get("asset_classes", "")).split(",")
                                          if x],
                        "currency": d.get("currency", "USD"),
                        "tz": d.get("tz", "UTC"),
                    })
            except Exception:
                pass
            regions = all_markets()
            for rg in regions:
                st = market_hours(rg["code"])
                rg["open"] = st["open"]
                rg["venues_tracked"] = counts.get(rg["code"], 0)
            return _send_json(h, {
                "regions": regions, "venues": venues,
                "config_path": "core/markets.py",
            })
        except Exception as e:
            return _err(h, "markets failed: {}".format(e), 500)

    # -- auth helpers --------------------------------------------------
    # Read-only market-data paths a trusted hosting proxy may call with
    # the shared service token: quotes/screener/symbols/universe/bases/
    # exchanges/stream-status. Mutating endpoints and account data are
    # deliberately NOT in this list -- a service token is a read key,
    # never a session.
    _SERVICE_READ_PATHS = (
        "/api/quotes", "/api/screener", "/api/symbols",
        "/api/universe", "/api/bases", "/api/exchanges",
        "/api/history", "/api/inference/longterm",
        "/api/stream/status",
    )

    def _is_service_read(self, h):
        """True when a trusted hosting proxy calls a read-only market
        data route with the shared service token, so the hosted UI can
        serve the edge's real (non-synthetic) quotes."""
        expected = os.environ.get("MAFUTANI_CHAIN_SERVICE_TOKEN", "")
        if not expected:
            return False
        path = urllib.parse.urlsplit(getattr(h, "path", "")).path
        if not any(path == p or path.startswith(p + "/")
                   for p in self._SERVICE_READ_PATHS):
            return False
        got = h.headers.get("X-Mafutani-Token", "")
        return bool(got) and hmac.compare_digest(str(got), str(expected))

    def _is_service_chain(self, h):
        """True when a trusted hosting proxy calls a chain route with the
        shared service token. Scope is deliberately chain paths only."""
        expected = os.environ.get("MAFUTANI_CHAIN_SERVICE_TOKEN", "")
        if not expected:
            return False
        path = urllib.parse.urlsplit(getattr(h, "path", "")).path
        if not path.startswith("/api/chain/"):
            return False
        got = h.headers.get("X-Mafutani-Token", "")
        return bool(got) and hmac.compare_digest(str(got), str(expected))

    def _service_chain_user(self, conn, h):
        email = (h.headers.get("X-Mafutani-User", "") or "").strip().lower()
        if not email or "@" not in email or len(email) > 254:
            return None
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if row is not None:
            return row
        # Chain identity only; no login credential is issued for this row.
        import secrets as _secrets
        try:
            from core.auth import pbkdf2_hash as _hash
            pwh = _hash(_secrets.token_urlsafe(32))
        except Exception:
            pwh = "service-chain-unusable"
        try:
            cur = conn.execute(
                "INSERT INTO users (email, password_hash, tier) VALUES (?, ?, 'Free')",
                (email, pwh))
            conn.commit()
        except Exception:
            conn.rollback()
        return conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

    def _identify(self, conn, h):
        """Who is calling, WITHOUT sending any response.

        Returns (kind, user, sess):
          'user'           session-authenticated user (user row, sess)
          'service_read'   trusted proxy token on a read-only path
          'service_chain'  trusted proxy token on a chain path
          'anon'           no identity
        Nothing here writes a response, so a handler can never
        double-respond: callers decide what an anonymous caller gets.
        """
        if self._is_service_read(h):
            return "service_read", None, None
        if self._is_service_chain(h):
            user = self._service_chain_user(conn, h)
            if user is not None:
                return "service_chain", user, None
            return "anon", None, None
        user, sess = _get_user_and_session(conn, h)
        if user is None:
            return "anon", None, None
        return "user", user, sess

    def _require_user(self, conn, h):
        """Backward-compatible wrapper: (user, sess) for authenticated
        callers; sends the 401 for anonymous ones. Prefer _identify in
        new code."""
        kind, user, sess = self._identify(conn, h)
        if kind in ("user", "service_chain"):
            return user, sess
        _err(h, "unauthorized", 401)
        return None, None

    def _require_read(self, conn, h):
        """Authorize a read-only market-data handler through ONE code
        path: a session OR the trusted service token. Sends the 401
        only for anonymous callers. Returns True when authorized."""
        kind, _user, _sess = self._identify(conn, h)
        if kind in ("user", "service_chain", "service_read"):
            return True
        _err(h, "unauthorized", 401)
        return None

    def _require_csrf(self, conn, h, sess):
        if self._is_service_chain(h):
            return True
        if not _check_csrf(h, sess):
            _err(h, "csrf mismatch", 403)
            return False
        return True

    def _require_admin(self, conn, h, user):
        try:
            ud = _row_to_dict(user)
            if str(ud.get("tier", "")).lower() == "admin":
                return True
        except Exception:
            pass
        _err(h, "admin only", 403)
        return False

    def _require_sensitive_stepup(self, conn, h, user, body=None):
        """Preventive control (not a compliance guarantee). When MAFUTANI_REQUIRE_2FA_FOR_SENSITIVE
        is enabled, require step-up TOTP for sensitive admin actions. '1'/'true' = require code if
        user has 2FA enabled; 'strict' = require 2FA enrollment and valid code."""
        mode = str(os.environ.get("MAFUTANI_REQUIRE_2FA_FOR_SENSITIVE", "") or "").strip().lower()
        if mode not in ("1", "true", "yes", "strict"):
            return True
        ud = _row_to_dict(user) if not isinstance(user, dict) else user
        enabled = int(ud.get("totp_enabled") or 0) == 1
        secret = str(ud.get("totp_secret") or "")
        body = body or {}
        code = str(body.get("stepup_code") or body.get("totp_code") or body.get("code") or "").strip()
        try:
            from core import authz as _az
        except Exception:
            _az = None
        if mode == "strict" and not enabled:
            _err(h, "sensitive action requires 2FA enrollment (MAFUTANI_REQUIRE_2FA_FOR_SENSITIVE=strict); not a compliance guarantee", 403)
            return False
        if enabled:
            if not code:
                _err(h, "sensitive action requires stepup_code (2FA/TOTP)", 403)
                return False
            if _az is None or not _az.verify_totp(secret, code):
                _err(h, "invalid stepup_code", 403)
                return False
            return True
        # mode 1/true but user not enrolled: allow (operator policy choice), but this is weaker.
        return True

    # -- auth endpoints ------------------------------------------------
    def _signup(self, conn, h):
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        email = str((data or {}).get("email", "")).strip().lower()
        password = str((data or {}).get("password", ""))
        if "@" not in email or len(email) < 3:
            return _err(h, "invalid email")
        if len(password) < 8:
            return _err(h, "password must be >= 8 chars")
        # ---- throttle signup per ip: stops mass account creation ------
        ip = _client_ip(h)
        # Per-IP signup throttle. Fails CLOSED for the same reason as
        # login: an unevaluable control must not become no control.
        signup_key = "ip:signup:{}".format(ip or "-")
        signup_policy = {"max_attempts": 10, "window": 3600, "base": 60}
        try:
            from core.authz import Throttle
            left = Throttle(conn, signup_key, **signup_policy).check()
            if left > 0:
                _audit(conn, None, "auth.signup_throttled", "", "paper",
                       {"ip": ip, "retry_in": left})
                return _err(h, "too many signups from this address — "
                               "retry in {}s".format(left), 429)
        except Exception as e:
            _audit(conn, None, "auth.throttle_unavailable", "", "paper",
                   {"where": "signup", "error": str(e)})
            return _err(h, "signup temporarily unavailable", 503)
        try:
            ex = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if ex is not None:
                # Counted with the SAME policy the check used.
                try:
                    Throttle(conn, signup_key, **signup_policy).fail()
                except Exception as e:
                    _audit(conn, None, "auth.throttle_unavailable", "", "paper",
                           {"where": "signup-record", "error": str(e)})
                return _err(h, "email already registered", 409)
            fns = _load("core.auth", ["pbkdf2_hash", "create_session"])
            pw = fns.get("pbkdf2_hash")
            if pw is None:
                import hashlib, secrets as _s
                salt = _s.token_bytes(16)
                dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
                pwh = "pbkdf2_sha256$200000${}${}".format(salt.hex(), dk.hex())
            else:
                pwh = pw(password)
            cur = conn.execute(
                "INSERT INTO users (email, password_hash, tier) VALUES (?, ?, 'Free')",
                (email, pwh))
            uid = cur.lastrowid
            # Referral: any tier can invite; the inviter earns an
            # operator-configured MFT commission (ledger entry, settled
            # through the ordinary wallet path). Best-effort: a referral
            # failure never blocks signup.
            try:
                ref = str((data or {}).get("referral", "")).strip()
                if ref:
                    from core.referrals import record_signup
                    ok, why = record_signup(conn, ref, uid)
                    if ok:
                        _audit(conn, uid, "auth.signup_referral", "", "Free",
                               {"referral": ref[:32]})
            except Exception:
                pass
            cs = fns.get("create_session")
            if cs is None:
                import secrets as _s2
                token = _s2.token_urlsafe(32)
                csrf = _s2.token_urlsafe(32)
                conn.execute(
                    "INSERT INTO sessions (token, user_id, created_at, expires_at, csrf_token)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (token, uid, int(time.time()), int(time.time()) + 86400, csrf))
                conn.commit()
            else:
                token, csrf, _exp = cs(conn, uid)
                conn.commit() if hasattr(conn, "commit") else None
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO risk_limits (user_id) VALUES (?)", (uid,))
                conn.commit()
            except Exception:
                pass
            # ---- full account provisioning: risk limits, default
            # watchlist, starter strategies. Same code path the seeder
            # uses, so a signup is as complete as a seeded account.
            prov = {}
            try:
                from core.provision import provision
                prov = provision(conn, uid, "Free")
            except Exception as e:
                prov = {"error": str(e)}
            _audit(conn, uid, "auth.signup", "Free", "paper",
                   {"email": email, "provisioned": bool(prov.get("watchlist"))})
            cookie = _set_session_cookie(h, token)
            if _wants_html(h):
                return _redirect(h, "/#/dashboard", cookie)
            return _send_json(h, {"user": {"id": uid, "email": email, "tier": "Free"},
                                  "csrf": csrf, "csrf_token": csrf,
                                  "session_token": token,
                                  "provisioned": prov},
                                  extra_headers=cookie)
        except Exception as e:
            msg = str(e)
            if "UNIQUE" in msg or "unique" in msg:
                return _err(h, "email already registered", 409)
            return _err(h, "signup failed", 500)

    def _login(self, conn, h):
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        email = str((data or {}).get("email", "")).strip().lower()
        password = str((data or {}).get("password", ""))
        code = str((data or {}).get("code", (data or {}).get("totp", ""))).strip()
        ip = _client_ip(h)
        # ---- brute-force throttle: identity AND ip scoped, exponential lock
        #
        # Fails CLOSED. If throttling cannot be evaluated we deny the
        # attempt rather than serve unlimited logins -- a broken control
        # must not silently become no control.
        try:
            from core.authz import Throttle, throttle_keys
        except Exception as e:
            _audit(conn, None, "auth.throttle_unavailable", "", "paper",
                   {"where": "login", "error": str(e)})
            return _err(h, "login temporarily unavailable", 503)
        for key in throttle_keys(email, ip):
            try:
                left = Throttle(conn, key).check()
            except Exception as e:
                _audit(conn, None, "auth.throttle_unavailable", "", "paper",
                       {"where": "login", "key": key, "error": str(e)})
                return _err(h, "login temporarily unavailable", 503)
            if left > 0:
                _audit(conn, None, "auth.login_throttled", "", "paper",
                       {"email": email, "retry_in": left})
                return _err(h, "too many login attempts — retry in {}s".format(left), 429)
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        fns = _load("core.auth", ["verify", "create_session"])
        vf = fns.get("verify")
        ok = False
        if row is not None:
            rd0 = _row_to_dict(row)
            if not int(rd0.get("disabled") or 0):
                try:
                    ok = vf(password, rd0.get("password_hash", "")) if vf else False
                except Exception:
                    ok = False
        if not ok:
            # Recorded with the same policy the check used, so the
            # recorded history and the check agree.
            for key in throttle_keys(email, ip):
                try:
                    Throttle(conn, key).fail()
                except Exception as e:
                    _audit(conn, None, "auth.throttle_unavailable", "", "paper",
                           {"where": "record", "key": key, "error": str(e)})
            if row is not None:
                try:
                    conn.execute("UPDATE users SET failed_logins = failed_logins + 1"
                                 " WHERE id = ?", (_row_to_dict(row)["id"],))
                    conn.commit()
                except Exception:
                    pass
            _audit(conn, None, "auth.login_failed", "", "paper", {"email": email})
            # generic message: never reveal whether the account exists
            return _err(h, "invalid credentials", 401)
        rd = _row_to_dict(row)
        # ---- second factor (TOTP or a single-use recovery code)
        if int(rd.get("totp_enabled") or 0):
            # Fails CLOSED: if the 2FA module cannot be loaded we must not
            # fall through to "password was enough". Skipping the second
            # factor on an internal error would turn a transient import
            # failure into a full account takeover path.
            try:
                from core import authz as _az
            except Exception as e:
                _audit(conn, rd["id"], "auth.twofa_unavailable", "", "paper",
                       {"error": str(e)})
                return _err(h, "two-factor verification unavailable", 503)
            twofa = None
            secret = rd.get("totp_secret", "")
            if code and _az.verify_totp(secret, code):
                twofa = "totp"
            elif code:
                matched, remaining = _az.verify_recovery_code(
                    rd.get("recovery_codes", "[]"), code)
                if matched:
                    twofa = "recovery"
                    conn.execute("UPDATE users SET recovery_codes = ? WHERE id = ?",
                                 (remaining, rd["id"]))
                    conn.commit()
            if twofa is None:
                # password was right but the 2nd factor is not: do NOT count
                # toward the lockout (a stolen password must not be able to
                # lock the owner out) — just demand the code.
                _audit(conn, rd["id"], "auth.2fa_required", rd.get("tier", ""),
                       "paper", {"email": email})
                return _err(h, "two-factor code required", 401,
                             extra={"twofa_required": True})
        if Throttle is not None:
            for key in throttle_keys(email, ip):
                Throttle(conn, key).ok()
        try:
            conn.execute("UPDATE users SET failed_logins = 0, last_login_ts = ?"
                         " WHERE id = ?", (int(time.time()), rd["id"]))
            conn.commit()
        except Exception:
            pass
        cs = fns.get("create_session")
        if cs is None:
            import secrets as _s2
            token = _s2.token_urlsafe(32)
            csrf = _s2.token_urlsafe(32)
            conn.execute(
                "INSERT INTO sessions (token, user_id, created_at, expires_at, csrf_token)"
                " VALUES (?, ?, ?, ?, ?)",
                (token, rd["id"], int(time.time()), int(time.time()) + 86400, csrf))
            conn.commit()
        else:
            token, csrf, _exp = cs(conn, rd["id"])
        _audit(conn, rd["id"], "auth.login", rd.get("tier", ""), "paper", {"email": email})
        cookie = _set_session_cookie(h, token)
        if _wants_html(h):
            return _redirect(h, "/#/dashboard", cookie)
        return _send_json(h, {"user": {"id": rd["id"], "email": rd["email"],
                                       "tier": rd.get("tier", "Free")},
                              "csrf": csrf, "csrf_token": csrf,
                              "session_token": token},
                          extra_headers=cookie)

    def _logout(self, conn, h):
        user, sess = _get_user_and_session(conn, h)
        if sess is not None and not _check_csrf(h, sess):
            return _err(h, "csrf mismatch", 403)
        token = _session_token(h)
        try:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            conn.commit()
        except Exception:
            pass
        if user is not None:
            _audit(conn, _row_to_dict(user).get("id"), "auth.logout",
                   _row_to_dict(user).get("tier", ""), "paper", {})
        return _send_json(h, {"ok": True},
                          extra_headers={"Set-Cookie": "session=; Path=/; Max-Age=0; {}"
                                         .format(_session_cookie_flags(h))})

    def _entitlements(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        try:
            from core.tiers import get_entitlements
            ent = get_entitlements(ud.get("tier", "Free"))
        except Exception:
            ent = {"tier": ud.get("tier", "Free")}
        ent["user"] = {"id": ud.get("id"), "email": ud.get("email"), "tier": ud.get("tier")}
        try:
            if _s is not None:
                sd = _row_to_dict(_s)
                ent["csrf"] = sd.get("csrf_token", "")
                ent["csrf_token"] = sd.get("csrf_token", "")
        except Exception:
            pass
        return _send_json(h, ent)

    # -- market data ---------------------------------------------------
    def _symbols(self, conn, h):
        try:
            rows = conn.execute("SELECT * FROM symbols ORDER BY symbol").fetchall()
            return _send_json(h, {"symbols": [_row_to_dict(r) for r in rows]})
        except Exception as e:
            return _err(h, "symbols failed: {}".format(e), 500)

    def _allocation(self, conn, h, qs):
        """Capital allocation from the account's own measured history.

        Reads the user's real fills, derives win rate, profit/loss ratio
        and net-of-cost edge per symbol, and returns a sized book. The
        load-bearing part is that a symbol with no positive net edge
        comes back at size zero with the reason attached -- the endpoint
        is expected to recommend doing nothing most of the time, and it
        says so per row rather than quietly omitting the row.
        """
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        try:
            equity = float(conn.execute(
                "SELECT cash FROM accounts WHERE user_id = ?",
                (ud["id"],)).fetchone()[0] or 0.0)
        except Exception:
            equity = 0.0
        try:
            equity += sum(
                float(_row_to_dict(r).get("qty") or 0)
                * float(_row_to_dict(r).get("last") or _row_to_dict(r).get("avg_price") or 0)
                for r in conn.execute(
                    "SELECT * FROM positions WHERE user_id = ? AND qty != 0",
                    (ud["id"],)).fetchall())
        except Exception:
            pass
        try:
            costs_bps = float((qs.get("costs_bps", ["4"])[0]) or 4)
        except (TypeError, ValueError):
            costs_bps = 4.0
        costs_bps = max(0.0, min(costs_bps, 500.0))
        # Pair up fills per symbol so a round trip is one observation.
        candidates = []
        try:
            rows = conn.execute(
                "SELECT * FROM fills WHERE user_id = ? ORDER BY id", (ud["id"],)
            ).fetchall()
        except Exception as e:
            return _err(h, "fills failed: {}".format(e), 500)
        by_symbol = {}
        for r in rows:
            fd = _row_to_dict(r)
            by_symbol.setdefault(str(fd.get("symbol", "")).upper(), []).append(fd)
        from engines.allocation import (allocate_book, edge_per_unit_risk,
                                        profit_loss_ratio, win_rate)
        for sym, fills in sorted(by_symbol.items()):
            if not sym:
                continue
            legs, open_leg = [], None
            for f in fills:
                q = float(f.get("qty") or 0)
                p = float(f.get("price") or 0)
                fee = float(f.get("fee") or 0)
                n_val = abs(q) * p
                if q > 0:
                    open_leg = {"qty": q, "price": p}
                elif q < 0 and open_leg is not None:
                    take = min(-q, open_leg["qty"])
                    legs.append({
                        "pnl": (p - open_leg["price"]) * take - fee,
                        "notional": take * p})
                    open_leg["qty"] -= take
                    if open_leg["qty"] <= 1e-12:
                        open_leg = None
            if not legs:
                continue
            wp, n = win_rate(legs)
            ratio = profit_loss_ratio(legs)
            edge = edge_per_unit_risk({}, legs, costs_bps=costs_bps)
            # Per-trade return volatility, for volatility targeting.
            rets = [l["pnl"] / l["notional"] for l in legs if l["notional"] > 0]
            vol = 0.0
            if len(rets) > 1:
                m = sum(rets) / len(rets)
                vol = (sum((x - m) ** 2 for x in rets) / len(rets)) ** 0.5
            candidates.append({
                "symbol": sym, "win_rate": wp, "ratio": ratio,
                "n_samples": n, "edge": edge,
                "trades_list": legs,
                "asset_vol_pct": vol * 100.0 if vol > 0 else 1.0,
            })
        book = allocate_book(equity, candidates, costs_bps=costs_bps,
                             target_vol_pct=1.0, max_fraction=0.25,
                             max_single=0.25)
        book["costs_bps"] = costs_bps
        book["symbols_measured"] = len(candidates)
        book["disclaimer"] = (
            "Size zero means the measured edge does not cover costs or is "
            "based on too few trades. That is the intended answer, not a "
            "missing calculation.")
        _audit(conn, ud["id"], "allocation.compute", ud.get("tier", ""), "paper",
               {"symbols": len(candidates), "deployed_pct": book["deployed_pct"]})
        return _send_json(h, book)

    def _quotes_all(self, conn, h, qs):
        """Latest quote for every enabled symbol, one row per symbol.

        The assets browser on Dashboard/Portfolio needs six fields per
        symbol and nothing else. /api/screener returns the full analysis
        row *including* a 200-element closes array per symbol -- 208KB and
        ~2.7s for 39 symbols, of which the browser used none. This is the
        same information for a fraction of the cost.

        Provenance gate: when this node runs a REAL tick source (not the
        simulator), symbols whose only book is synthetic are excluded
        unless the operator explicitly opts in with
        MAFUTANI_ALLOW_SYNTHETIC_QUOTES=1. A simulated price must never
        masquerade as market data in user-facing operation.
        """
        if not self._require_read(conn, h):
            return True
        live_only = False
        try:
            from ticks.engine import engine_enabled
            if engine_enabled():
                src = os.environ.get("MAFUTANI_TICKS_SOURCE",
                                     "sim").strip().lower()
                live_only = src not in ("", "sim", "simulator") and \
                    os.environ.get("MAFUTANI_ALLOW_SYNTHETIC_QUOTES",
                                   "0") != "1"
        except Exception:
            live_only = False
        try:
            syms = conn.execute(
                "SELECT symbol, name, asset_type, exchange FROM symbols"
                " WHERE enabled = 1 ORDER BY symbol").fetchall()
        except Exception as e:
            return _err(h, "symbols failed: {}".format(e), 500)
        out = []
        excluded = 0
        for r in syms:
            d = _row_to_dict(r)
            sym = str(d.get("symbol") or "").upper()
            if not sym:
                continue
            item = {"symbol": sym, "name": d.get("name", ""),
                    "asset_type": d.get("asset_type", ""),
                    "exchange": d.get("exchange", "")}
            try:
                q = conn.execute(
                    "SELECT bid, ask, last, ts, source FROM quotes_l1"
                    " WHERE symbol = ? ORDER BY ts DESC LIMIT 1",
                    (sym,)).fetchone()
            except Exception:
                q = None
            if q is not None:
                qd = _row_to_dict(q)
                source = str(qd.get("source") or "").strip().lower()
                if live_only and source in ("", "synthetic", "sim"):
                    excluded += 1
                    continue
                item["last"] = qd.get("last")
                item["bid"] = qd.get("bid")
                item["ask"] = qd.get("ask")
                item["source"] = qd.get("source", "")
                try:
                    bid, ask = float(qd.get("bid") or 0), float(qd.get("ask") or 0)
                    mid = (bid + ask) / 2.0
                    if mid > 0:
                        item["spread_bps"] = round((ask - bid) / mid * 10000.0, 3)
                except (TypeError, ValueError):
                    pass
            try:
                c = conn.execute(
                    "SELECT close FROM candles_1m WHERE symbol = ?"
                    " ORDER BY ts DESC LIMIT 1", (sym,)).fetchone()
                if c is not None:
                    item["prev_close"] = float(c[0] or 0) or None
            except Exception:
                pass
            last = item.get("last")
            prev = item.get("prev_close")
            try:
                if last and prev and float(prev) > 0:
                    item["change_pct"] = round(
                        (float(last) - float(prev)) / float(prev) * 100.0, 3)
            except (TypeError, ValueError):
                pass
            try:
                v = conn.execute(
                    "SELECT volume FROM candles_1m WHERE symbol = ?"
                    " ORDER BY ts DESC LIMIT 1", (sym,)).fetchone()
                if v is not None:
                    item["volume"] = float(v[0] or 0)
            except Exception:
                pass
            out.append(item)
        return _send_json(h, {"quotes": out, "count": len(out),
                              "live_only": live_only,
                              "synthetic_excluded": excluded})

    def _quote(self, conn, h, qs):
        """Latest stored quote for one symbol.

        Read-only and side-effect free, so it needs no CSRF token. The
        Scalp Lab shows this next to the symbol input so the operator can
        confirm they are previewing the market they think they are.
        """
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
        if not symbol:
            return _err(h, "symbol required")
        try:
            r = conn.execute(
                "SELECT symbol, ts, bid, ask, last, bid_size, ask_size, source"
                " FROM quotes_l1 WHERE symbol = ? ORDER BY ts DESC LIMIT 1",
                (symbol,)).fetchone()
        except Exception as e:
            return _err(h, "quote failed: {}".format(e), 500)
        if r is None:
            return _send_json(h, {"symbol": symbol, "last": None, "found": False})
        q = _row_to_dict(r)
        bid, ask = q.get("bid"), q.get("ask")
        try:
            mid = (float(bid) + float(ask)) / 2.0
            if mid > 0:
                q["spread_bps"] = round((float(ask) - float(bid)) / mid * 10000.0, 2)
        except (TypeError, ValueError):
            pass
        q["found"] = True
        return _send_json(h, q)

    def _candles(self, conn, h, qs):
        symbol = (qs.get("symbol", [""])[0] or "").strip()
        if not symbol:
            return _err(h, "symbol required")
        try:
            limit = int(qs.get("limit", ["200"])[0])
        except (TypeError, ValueError):
            limit = 200
        limit = max(1, min(limit, 5000))

        # Resolution routing.
        #
        # `tf` was already being sent by the frontend (web/app.js) and was
        # being silently ignored, so every chart read candles_1m and the
        # daily bars fetched into candles_1d were invisible. This is a bug,
        # not a feature request: the parameter existed on one side only.
        #
        # The table name comes from a fixed map and is never interpolated
        # from user input -- a `tf` of `1m; DROP TABLE candles_1m` must not
        # reach the query. An unrecognised tf falls back to 1m rather than
        # erroring, because a chart that renders at the wrong resolution is
        # recoverable and one that fails to render is not; the response
        # reports the resolution actually used so the mismatch is visible.
        tf = (qs.get("tf", ["1m"])[0] or "1m").strip().lower()
        table = _CANDLE_TABLES.get(tf, "candles_1m")
        resolved = tf if tf in _CANDLE_TABLES else "1m"

        try:
            rows = conn.execute(
                "SELECT symbol, ts, open, high, low, close, volume FROM "
                + table + " WHERE symbol = ? ORDER BY ts DESC LIMIT ?",
                (symbol, limit)).fetchall()
            out = [_row_to_dict(r) for r in rows][::-1]
            return _send_json(h, {"symbol": symbol, "tf": resolved,
                                  "table": table, "candles": out})
        except Exception as e:
            return _err(h, "candles failed: {}".format(e), 500)

    def _chart_context(self, conn, h, qs):
        """Per-bar regime + anomaly flags for the chart.

        Separate from /api/anomalies, which is a cross-symbol screener --
        "which instruments look unusual right now" -- and cannot answer
        "what was the regime on the bar under the cursor".

        Reads the same table /api/candles serves for the same `tf`, through
        the same map, so the candles and the context can never describe
        different series. This used to hardcode candles_1m while the chart
        already served candles_1d for a daily symbol.
        """
        symbol = (qs.get("symbol", [""])[0] or "").strip()
        if not symbol:
            return _err(h, "symbol required")
        try:
            limit = int(qs.get("limit", ["200"])[0])
        except (TypeError, ValueError):
            limit = 200
        limit = max(30, min(limit, 2000))

        tf = (qs.get("tf", ["1m"])[0] or "1m").strip().lower()
        table = _CANDLE_TABLES.get(tf, "candles_1m")
        resolved = tf if tf in _CANDLE_TABLES else "1m"

        try:
            rows = conn.execute(
                "SELECT ts, open, high, low, close, volume FROM "
                + table + " WHERE symbol = ? ORDER BY ts DESC LIMIT ?",
                (symbol, limit)).fetchall()
            candles = [_row_to_dict(r) for r in rows][::-1]
        except Exception as e:
            return _err(h, "chart context failed: {}".format(e), 500)
        if not candles:
            # Same shape as a populated response. An earlier version returned
            # a short dict here, so a client reading `regime.basis` worked
            # for a symbol with data and raised KeyError for one without --
            # the failure arriving only on symbols an operator was least
            # likely to have tested.
            try:
                from engines.anomaly import get_resolution
                res_desc = get_resolution(resolved).describe()
            except Exception:
                res_desc = {"name": resolved}
            return _send_json(h, {
                "symbol": symbol, "n": 0, "series": [],
                "basis": "no-data", "tf": resolved, "table": table,
                "resolution": res_desc, "kurtosis": None, "cut_z": None,
                "n_threshold": 0,
                "regime": {"expansion": None, "compression": None,
                           "basis": "no-data"},
            })
        try:
            from engines.anomaly import chart_context
            ctx = chart_context([c.get("close") for c in candles],
                                candles=candles, tf=resolved)
        except Exception as e:
            return _err(h, "chart context failed: {}".format(e), 500)
        ctx["symbol"] = symbol
        ctx["table"] = table
        return _send_json(h, ctx)

    def _chart_position(self, conn, h, qs):
        """Position + cost context for one symbol, for the chart overlay.

        Deliberately narrow rather than reusing /api/portfolio. That
        endpoint returns the whole book and needs a session; the chart
        needs one row and its arithmetic. Fetching 30 positions to draw one
        entry line is the same mistake /api/quotes fixed for the asset
        table.

        Returns null `position` when flat -- a flat book is a normal state,
        not an error, and the caller draws nothing rather than a zero line.
        """
        symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
        if not symbol:
            return _err(h, "symbol required")
        pos = None
        try:
            rows = conn.execute(
                "SELECT symbol, qty, avg_price, realized_pnl"
                " FROM positions WHERE symbol = ?", (symbol,)).fetchall()
            if rows:
                r = rows[0]
                qty = float(r["qty"] or 0.0)
                # A zero-quantity row is flat, not a position. Reporting it
                # as one draws an entry line at avg_price 0 (or a stale
                # average) and labels it "LONG 0", which reads as an open
                # position when the book is empty.
                if qty:
                    pos = {"symbol": r["symbol"],
                           "qty": qty,
                           "avg_price": float(r["avg_price"] or 0.0),
                           "realized_pnl": float(r["realized_pnl"] or 0.0)}
        except Exception:
            pos = None

        # Last traded price from the 1m tape. Fall back to the newest quote
        # row so the P&L is not pinned to a stale bar when the feed is
        # quiet.
        last = None
        try:
            row = conn.execute(
                "SELECT close FROM candles_1m WHERE symbol = ?"
                " ORDER BY ts DESC LIMIT 1", (symbol,)).fetchone()
            if row and row["close"]:
                last = float(row["close"])
        except Exception:
            pass
        if last is None:
            try:
                row = conn.execute(
                    "SELECT last FROM quotes_l1 WHERE symbol = ?"
                    " ORDER BY ts DESC LIMIT 1", (symbol,)).fetchone()
                if row and row["last"]:
                    last = float(row["last"])
            except Exception:
                pass

        unreal = None
        if pos and pos["avg_price"] and last is not None:
            unreal = (last - pos["avg_price"]) * pos["qty"]

        # Round-trip cost for this instrument's tier and mode. This is the
        # number that decides whether a signal is a trade: a dislocation of
        # a few basis points against a ~70 bps round trip is not a small
        # edge, it is a reason not to trade.
        cost_bps = None
        try:
            tier = (qs.get("tier", ["Free"])[0] or "Free")
            mode = (qs.get("mode", ["paper"])[0] or "paper").strip().lower()
            if mode not in ("paper", "live"):
                mode = "paper"
            from engines.fees import fee_bps
            cost_bps = float(fee_bps(tier=tier, mode=mode)) * 2.0
        except Exception:
            cost_bps = None

        return _send_json(h, {"symbol": symbol, "position": pos,
                              "last": last, "unrealized_pnl": unreal,
                              "round_trip_cost_bps": cost_bps})

    def _history(self, conn, h, qs):
        """Long-memory read: the last 1/5/10/15/20/25/30 years of bars.

        Served from the tiered candle store (1m -> 1h -> 1d rollups of
        the live tick stream). `tf=auto` picks the coarsest tier that
        still covers the requested horizon. Nothing here is synthetic:
        tiers hold exactly what the live feed produced plus deliberate
        operator backfills from real sources.
        """
        if not self._require_read(conn, h):
            return True
        from ticks import history
        symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
        if not symbol:
            return _err(h, "symbol required", 400)
        try:
            years = float(qs.get("years", ["5"])[0])
        except (TypeError, ValueError):
            years = 5.0
        if years not in history.HORIZONS:
            return _err(h, "years must be one of {}".format(
                ", ".join(str(x) for x in history.HORIZONS)), 400)
        tf = (qs.get("tf", ["auto"])[0] or "auto").strip().lower()
        if tf not in ("auto", "1m", "1h", "1d"):
            return _err(h, "tf must be auto/1m/1h/1d", 400)
        try:
            limit = int(qs.get("limit", ["0"])[0] or 0)
        except (TypeError, ValueError):
            limit = 0
        try:
            bars, tier_used, window = history.read_range(
                conn, symbol, years, tf=tf,
                limit=max(0, limit) or None)
        except ValueError as e:
            return _err(h, str(e), 400)
        return _send_json(h, {
            "symbol": symbol, "years": years, "tf": tf,
            "tier_used": tier_used, "count": len(bars),
            "window_years": round(window / (365 * 86400), 3),
            "candles": bars,
            "note": "tiered long memory of the live tick stream; "
                    "not synthetic. Coverage is limited by each node's "
                    "retention and backfill."})

    def _inference_longterm(self, conn, h, qs):
        """30-year forward inference from the long-memory store.

        Statistical projection (block bootstrap + volatility clustering)
        over the node's own historical bars. Explicitly inference, not
        prediction. Requires >=1 year of daily history for the symbol;
        never padded with simulated data.
        """
        if not self._require_read(conn, h):
            return True
        from engines import longterm
        from ticks import history
        symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
        if not symbol:
            return _err(h, "symbol required", 400)
        try:
            horizon = int(qs.get("horizon_years", ["30"])[0])
        except (TypeError, ValueError):
            horizon = 30
        try:
            years_back = float(qs.get("years_back", ["30"])[0])
        except (TypeError, ValueError):
            years_back = 30.0
        try:
            seed = int(qs.get("seed", [str(longterm.DEFAULT_SEED)])[0])
        except (TypeError, ValueError):
            seed = longterm.DEFAULT_SEED
        try:
            bars, tier_used, window = history.read_range(
                conn, symbol, years_back, tf="1d")
        except ValueError as e:
            return _err(h, str(e), 400)
        closes = [b.get("close") for b in bars]
        try:
            proj = longterm.project(closes, horizon_years=horizon,
                                    seed=seed)
        except ValueError as e:
            return _err(h, str(e), 400)
        proj["symbol"] = symbol
        proj["history_window_years"] = round(window / (365 * 86400), 3)
        proj["history_bars_used"] = len(closes)
        return _send_json(h, proj)

    def _screener_rows(self, conn, min_vol=0.0, max_spread=1e9,
                      exchange=None, asset_type=None, region=None):
        """Shared scanner: per-symbol analysis rows (used by screener,
        exchanges aggregation, and analysis). Returns list of dicts."""
        from engines.analysis import analyze_symbol
        sql = "SELECT * FROM symbols WHERE enabled = 1"
        params = []
        if exchange:
            sql += " AND exchange = ?"
            params.append(exchange)
        if asset_type:
            sql += " AND asset_type = ?"
            params.append(asset_type)
        # ---- global markets: restrict to a region (AMER/EMEA/APAC) -----
        region_code = None
        if region:
            try:
                from core.markets import normalize_region
                region_code = normalize_region(region)
            except Exception:
                region_code = None
        syms = conn.execute(sql, params).fetchall()
        if region_code:
            from core.markets import region_for_venue
            venues = conn.execute("SELECT code, region FROM exchanges").fetchall()
            allowed = {r[0] for r in venues
                       if region_for_venue(r[0], r[1]) == region_code}
            syms = [s for s in syms
                    if str(_row_to_dict(s).get("exchange", "")) in allowed]
        vol_by_sym = volume_by_symbol(conn)
        rows = []
        # COT contracts are resolved once per scan, not per symbol. The
        # resolution is a LIKE query against ~470 market names and the
        # scanner walks every enabled symbol, so doing it inline turned a
        # cheap query into 40 of them.
        cot_cache = _cot_resolver(conn)
        for s in syms:
            meta = _row_to_dict(s)
            sym = meta.get("symbol", "")
            qd = {}
            q = conn.execute("SELECT * FROM quotes_l1 WHERE symbol = ? ORDER BY ts DESC LIMIT 1",
                             (sym,)).fetchone()
            if q is not None:
                qd = _row_to_dict(q)
            vol = vol_by_sym.get(sym, 0.0)
            closes = candles = []
            try:
                crows = conn.execute(
                    "SELECT close FROM candles_1m WHERE symbol = ?"
                    " ORDER BY ts DESC LIMIT 200", (sym,)).fetchall()
                closes = [float(r[0]) for r in crows][::-1]
            except Exception:
                closes = []
            try:
                crows = conn.execute(
                    "SELECT ts, open, high, low, close, volume FROM candles_1m"
                    " WHERE symbol = ? ORDER BY ts DESC LIMIT 200", (sym,)).fetchall()
                candles = [_row_to_dict(r) for r in crows][::-1]
            except Exception:
                candles = []
            if vol >= min_vol:
                an = analyze_symbol(sym, closes, qd, meta, candles,
                                    cot=cot_cache(sym))
                # region label travels with every row so the UI can group
                try:
                    from core.markets import region_for_venue
                    rgn = region_for_venue(meta.get("exchange", "")) or ""
                except Exception:
                    rgn = ""
                row = {"symbol": sym, "name": meta.get("name", ""),
                       "asset_type": meta.get("asset_type", ""),
                       "exchange": meta.get("exchange", ""),
                       "region": rgn,
                       "currency": meta.get("currency", "USD"),
                       "sector": meta.get("sector", ""),
                       "source": str(qd.get("source") or ""),
                       "bid": _f(qd.get("bid")), "ask": _f(qd.get("ask")),
                       "last": _f(qd.get("last")), "volume": vol,
                       "spread_bps": an.get("spread_bps"),
                       "rsi14": an.get("rsi14"), "trend": an.get("trend"),
                       "trend_strength": an.get("trend_strength"),
                       "momentum_pct": an.get("momentum_pct"),
                       "session_pct": an.get("session_pct"),
                       "vol_ann_pct": an.get("vol_ann_pct"),
                       "atr_pct": an.get("atr_pct"),
                       "rel_volume": an.get("rel_volume"),
                       "score": an.get("score"), "bias": an.get("bias"),
                       "reason": an.get("reason"), "summary": an.get("summary"),
                       "hurst": an.get("hurst"), "regime": an.get("regime"),
                       "regime_description": an.get("regime_description"),
                       "tf_alignment": an.get("tf_alignment"),
                       "tf_verdict": an.get("tf_verdict"),
                       "timeframes": an.get("timeframes", []),
                       "anomaly_score": an.get("anomaly_score"),
                       "anomalies": an.get("anomalies", []),
                       "research_class": an.get("research_class"),
                       "drivers": an.get("drivers", []),
                       "leverage": an.get("leverage"),
                       "cot": an.get("cot"),
                       "closes": closes}
                if row["spread_bps"] is not None and row["spread_bps"] > max_spread:
                    continue
                rows.append(row)
        return rows

    def _universe(self, conn, h, qs):
        """Cross-market breadth for the intelligence report: classes,
        movers, regions and coverage, computed from the same screener
        rows every other page uses (no separate data path to drift)."""
        if not self._require_read(conn, h):
            return True
        try:
            rows = self._screener_rows(conn)
            # Same provenance gate as /api/screener and /api/quotes:
            # on a live node the intelligence report must not mix
            # simulated prices into breadth/movers.
            if self._live_only_quotes():
                rows = [r for r in rows
                        if str(r.get("source") or "").strip().lower()
                        not in ("", "synthetic", "sim")]
        except Exception as e:
            return _err(h, "universe failed: {}".format(e), 500)

        def change_pct(row):
            try:
                sp = row.get("session_pct")
                if sp is not None:
                    return float(sp)
            except (TypeError, ValueError):
                pass
            closes = row.get("closes") or []
            if len(closes) >= 2 and closes[0] and closes[0] > 0:
                return (closes[-1] - closes[0]) / closes[0] * 100.0
            return 0.0

        def rsi14(closes, periods=14):
            try:
                closes = [float(c) for c in (closes or [])[- (periods + 1):]]
            except (TypeError, ValueError):
                return None
            if len(closes) < periods + 1:
                return None
            gains, losses = 0.0, 0.0
            for i in range(1, periods + 1):
                d = closes[i] - closes[i - 1]
                gains += max(d, 0.0)
                losses += max(-d, 0.0)
            if losses == 0:
                return 100.0
            rs = (gains / periods) / (losses / periods)
            return round(100.0 - 100.0 / (1.0 + rs), 1)

        instruments, gainers, losers = [], [], []
        classes = {}
        regions = {}
        up = down = flat = 0
        with_data = 0
        for row in rows:
            chg = change_pct(row)
            if chg > 0.05:
                up += 1
            elif chg < -0.05:
                down += 1
            else:
                flat += 1
            closes = row.get("closes") or []
            if closes:
                with_data += 1
            inst = {"symbol": row.get("symbol"), "name": row.get("name"),
                    "asset_type": row.get("asset_type"),
                    "last": row.get("last"), "change_pct": round(chg, 3),
                    "regime": row.get("regime"),
                    "region": row.get("region")}
            instruments.append(inst)
            mov = {"symbol": row.get("symbol"), "last": row.get("last"),
                   "change_pct": round(chg, 3),
                   "trend": row.get("regime") or "—",
                   "rsi14": rsi14(closes),
                   "asset_type": row.get("asset_type")}
            if chg > 0.05:
                gainers.append(mov)
            elif chg < -0.05:
                losers.append(mov)
            at = row.get("asset_type") or "other"
            cls = classes.setdefault(
                at, {"asset_type": at, "count": 0, "up": 0, "down": 0,
                     "chg_sum": 0.0, "rsi_sum": 0.0, "rsi_n": 0})
            cls["count"] += 1
            if chg > 0.05:
                cls["up"] += 1
            elif chg < -0.05:
                cls["down"] += 1
            cls["chg_sum"] += chg
            r14 = rsi14(closes)
            if r14 is not None:
                cls["rsi_sum"] += r14
                cls["rsi_n"] += 1
            rgn = row.get("region") or "unassigned"
            rg = regions.setdefault(rgn, {"region": rgn, "count": 0,
                                          "up": 0, "down": 0})
            rg["count"] += 1
            if chg > 0.05:
                rg["up"] += 1
            elif chg < -0.05:
                rg["down"] += 1

        gainers.sort(key=lambda r: r["change_pct"], reverse=True)
        losers.sort(key=lambda r: r["change_pct"])
        class_rows = [{
            "asset_type": c["asset_type"], "count": c["count"],
            "up": c["up"], "down": c["down"],
            "avg_change_pct": round(c["chg_sum"] / c["count"], 3)
            if c["count"] else None,
            "avg_rsi": round(c["rsi_sum"] / c["rsi_n"], 1)
            if c["rsi_n"] else None,
        } for c in classes.values()]
        breadth = {"up": up, "down": down, "flat": flat,
                   "total": len(rows)}
        regime = "mixed"
        if breadth["total"] >= 5:
            if up > down * 1.5:
                regime = "risk-on"
            elif down > up * 1.5:
                regime = "risk-off"
        return _send_json(h, {
            "scanned": len(rows), "regime": regime,
            "breadth": breadth,
            "classes": class_rows,
            "gainers": gainers[:10], "losers": losers[:10],
            "regions": list(regions.values()),
            "instruments": instruments,
            "coverage": {"instruments": len(rows),
                         "with_data": with_data}})

    def _bases(self, conn, h, qs):
        """Consolidation bases (ports, airports, docks, SEZs, dry ports,
        logistics hubs). Informational context only -- not legal title,
        registry, or operating status."""
        if not self._require_read(conn, h):
            return True
        try:
            region = (qs.get("region", [""])[0] or "").strip().upper()
            btype = (qs.get("type", [""])[0] or "").strip().lower()
            symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
            sql = ("SELECT * FROM consolidation_bases WHERE 1=1")
            args = []
            if region:
                sql += " AND region = ?"
                args.append(region)
            if btype:
                sql += " AND type = ?"
                args.append(btype)
            sql += " ORDER BY region, type, name"
            rows = conn.execute(sql, args).fetchall()
        except Exception as e:
            return _err(h, "bases failed: {}".format(e), 500)
        import json as _json
        bases = []
        types = {}
        for r in rows:
            d = _row_to_dict(r)
            try:
                d["related_symbols"] = _json.loads(
                    d.get("related_symbols") or "[]")
            except Exception:
                d["related_symbols"] = []
            if symbol and symbol not in d["related_symbols"]:
                continue
            bases.append(d)
            types[d.get("type", "")] = types.get(d.get("type", ""), 0) + 1
        return _send_json(h, {"bases": bases, "types": types})

    def _live_only_quotes(self):
        """True when this node runs a REAL tick source (not the
        simulator) and the operator has not opted back into synthetic
        books (MAFUTANI_ALLOW_SYNTHETIC_QUOTES=1). When true, synthetic
        prices are excluded from user-facing quote/screener responses:
        a simulated price must never masquerade as market data."""
        try:
            from ticks.engine import engine_enabled
            if not engine_enabled():
                return False
            src = os.environ.get("MAFUTANI_TICKS_SOURCE",
                                 "sim").strip().lower()
            return src not in ("", "sim", "simulator") and \
                os.environ.get("MAFUTANI_ALLOW_SYNTHETIC_QUOTES",
                               "0") != "1"
        except Exception:
            return False

    def _screener(self, conn, h, qs):
        try:
            min_vol = float((qs.get("min_vol", ["0"])[0] or 0))
        except (TypeError, ValueError):
            min_vol = 0.0
        try:
            max_spread = float((qs.get("max_spread_bps", ["1000000"])[0] or 1000000))
        except (TypeError, ValueError):
            max_spread = 1e9
        exchange = (qs.get("exchange", [""])[0] or "").strip() or None
        asset_type = (qs.get("asset_type", [""])[0] or "").strip() or None
        region = (qs.get("region", [""])[0] or "").strip() or None
        try:
            out = self._screener_rows(conn, min_vol=min_vol, max_spread=max_spread,
                                      exchange=exchange, asset_type=asset_type,
                                      region=region)
            # Provenance gate: on a live node, drop synthetic-only books
            # from the assets browser unless the operator opts back in.
            live_only = self._live_only_quotes()
            if live_only:
                kept = []
                for row in out:
                    src = str(row.get("source") or
                              row.get("quote_source") or "").strip().lower()
                    if src in ("", "synthetic", "sim"):
                        continue
                    kept.append(row)
                return _send_json(h, {"results": kept,
                                      "live_only": True,
                                      "synthetic_excluded":
                                          len(out) - len(kept)})
            return _send_json(h, {"results": out})
        except Exception as e:
            return _err(h, "screener failed: {}".format(e), 500)

    def _exchanges(self, conn, h):
        """Venue intelligence: each exchange's asset mix, volume, avg
        spread, avg setup score, and highest-conviction symbol."""
        try:
            from engines.analysis import aggregate_exchanges
            rows = self._screener_rows(conn)
            agg = {a["exchange"]: a for a in aggregate_exchanges(rows)}
            meta_rows = conn.execute("SELECT * FROM exchanges ORDER BY code").fetchall()
            out = []
            for r in meta_rows:
                m = _row_to_dict(r)
                code = m["code"]
                a = agg.get(code) or {}
                out.append({
                    "code": code, "name": m.get("name", code),
                    "type": m.get("type", "exchange"),
                    "asset_classes": (m.get("asset_classes") or "").split(","),
                    "region": m.get("region", ""), "currency": m.get("currency", "USD"),
                    "tz": m.get("tz", "UTC"), "notes": m.get("notes", ""),
                    "symbol_count": a.get("symbol_count", 0),
                    "symbols": a.get("symbols", []),
                    "total_volume": a.get("total_volume", 0.0),
                    "avg_spread_bps": a.get("avg_spread_bps"),
                    "avg_score": a.get("avg_score"),
                    "top_symbol": a.get("top_symbol"),
                })
            return _send_json(h, {"exchanges": out})
        except Exception as e:
            return _err(h, "exchanges failed: {}".format(e), 500)

    def _analysis(self, conn, h, qs):
        """Deep single-symbol intelligence: technicals + commodity card +
        venue context + leverage notes."""
        symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
        if not symbol:
            return _err(h, "symbol required")
        try:
            meta_row = conn.execute("SELECT * FROM symbols WHERE symbol = ?", (symbol,)).fetchone()
            if meta_row is None:
                return _err(h, "unknown symbol: {}".format(symbol), 404)
            rows = self._screener_rows(conn)
            hit = next((r for r in rows if r["symbol"] == symbol), None)
            if hit is None:
                # symbol exists but has no data yet — minimal analysis base
                hit = {"symbol": symbol, "closes": [], "spread_bps": None,
                       "score": None, "bias": "flat", "reason": "no market data yet",
                       "summary": "no market data yet"}
            meta = _row_to_dict(meta_row)
            ex = {}
            if meta.get("exchange"):
                er = conn.execute("SELECT * FROM exchanges WHERE code = ?",
                                  (meta["exchange"],)).fetchone()
                if er is not None:
                    ex = _row_to_dict(er)
            card = None
            try:
                from engines.analysis import COMMODITY_CARDS
                card = COMMODITY_CARDS.get(symbol)
            except Exception:
                card = None
            payload = {
                "analysis": hit,
                "symbol": {"symbol": symbol, "name": meta.get("name", ""),
                           "asset_type": meta.get("asset_type", ""),
                           "exchange": meta.get("exchange", ""),
                           "currency": meta.get("currency", "USD"),
                           "sector": meta.get("sector", ""),
                           "tick_size": meta.get("tick_size"),
                           "lot_size": meta.get("lot_size")},
                "exchange": ex if ex else None,
                "research": card,
            }
            return _send_json(h, payload)
        except Exception as e:
            return _err(h, "analysis failed: {}".format(e), 500)

    def _anomalies(self, conn, h, qs):
        """Anomaly radar: highest-anomaly-score instruments with their
        flagged events, sorted by severity. Returns scan-wide stats
        (scanned/flagged clean/kind breakdown) plus flagged results."""
        try:
            min_score = float((qs.get("min_score", ["1"])[0] or 1))
        except (TypeError, ValueError):
            min_score = 1.0
        try:
            show_all = (qs.get("all", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
        except Exception:
            show_all = False
        try:
            rows = self._screener_rows(conn)
            flagged = [r for r in rows if (r.get("anomaly_score") or 0) >= min_score]
            flagged.sort(key=lambda r: (r.get("anomaly_score") or 0), reverse=True)
            clean = [r for r in rows if (r.get("anomaly_score") or 0) < min_score]
            kinds = {}
            for r in flagged:
                for a in (r.get("anomalies") or []):
                    k = a.get("kind") or "unknown"
                    kinds[k] = kinds.get(k, 0) + 1
            by_sev = {"high": 0, "medium": 0, "low": 0}
            for r in flagged:
                for a in (r.get("anomalies") or []):
                    s = a.get("severity") or "low"
                    if s in by_sev:
                        by_sev[s] += 1
            out = []
            for r in flagged:
                out.append({
                    "symbol": r["symbol"], "name": r.get("name", ""),
                    "asset_type": r.get("asset_type", ""),
                    "exchange": r.get("exchange", ""),
                    "last": r.get("last"), "score": r.get("score"),
                    "bias": r.get("bias"), "regime": r.get("regime"),
                    "tf_alignment": r.get("tf_alignment"),
                    "anomaly_score": r.get("anomaly_score"),
                    "anomalies": r.get("anomalies", []),
                    "summary": r.get("summary"),
                })
            if show_all:
                for r in clean:
                    out.append({
                        "symbol": r["symbol"], "name": r.get("name", ""),
                        "asset_type": r.get("asset_type", ""),
                        "exchange": r.get("exchange", ""),
                        "last": r.get("last"), "score": r.get("score"),
                        "bias": r.get("bias"), "regime": r.get("regime"),
                        "tf_alignment": r.get("tf_alignment"),
                        "anomaly_score": r.get("anomaly_score"),
                        "anomalies": r.get("anomalies", []),
                        "summary": r.get("summary"),
                    })
            payload = {
                "results": out, "total": len(out),
                "scanned": len(rows), "flagged": len(flagged),
                "clean": len(clean), "kinds": kinds, "by_severity": by_sev,
            }
            return _send_json(h, payload)
        except Exception as e:
            return _err(h, "anomalies failed: {}".format(e), 500)

    # -- watchlists ----------------------------------------------------
    def _wl_list(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        uid = _row_to_dict(user)["id"]
        rows = conn.execute("SELECT * FROM watchlists WHERE user_id = ? ORDER BY id",
                            (uid,)).fetchall()
        items = []
        for r in rows:
            d = _row_to_dict(r)
            try:
                d["symbols"] = json.loads(d.get("symbols_json", "[]"))
            except Exception:
                d["symbols"] = []
            items.append(d)
        return _send_json(h, {"watchlists": items})

    def _wl_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        name = str(data.get("name", "default"))[:64] or "default"
        syms = data.get("symbols", data.get("symbols_json", []))
        if isinstance(syms, str):
            try:
                syms = json.loads(syms)
            except Exception:
                syms = [syms]
        syms = list(syms or [])
        ud = _row_to_dict(user)
        uid = ud["id"]
        # RFC-001's max_symbols, enforced. Declared in ENTITLEMENTS since the
        # schema landed and read by nothing until now.
        from core.tiers import check_symbol_budget, max_symbols, tracked_symbols
        ok, why = check_symbol_budget(conn, uid, ud.get("tier", "Free"), syms)
        if not ok:
            return _err(h, why, 403, extra={
                "max_symbols": max_symbols(ud.get("tier", "Free")),
                "tracked": len(tracked_symbols(conn, uid)),
            })
        cur = conn.execute("INSERT INTO watchlists (user_id, name, symbols_json)"
                           " VALUES (?, ?, ?)", (uid, name, json.dumps(syms)))
        conn.commit()
        return _send_json(h, {"id": cur.lastrowid, "name": name, "symbols": syms}, status=201)

    def _wl_delete(self, conn, h, path):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        wid = path.rsplit("/", 1)[-1]
        try:
            wid_i = int(wid)
        except (TypeError, ValueError):
            return _err(h, "invalid id")
        uid = _row_to_dict(user)["id"]
        cur = conn.execute("DELETE FROM watchlists WHERE id = ? AND user_id = ?",
                           (wid_i, uid))
        conn.commit()
        if cur.rowcount == 0:
            return _err(h, "not found", 404)
        return _send_json(h, {"ok": True})

    # -- strategies / preview ------------------------------------------
    def _strategies(self, conn, h):
        """Canonical strategy catalogue.

        The `strategies` table stores the row identity (id, mode, tier)
        but its params_json drifts from what the engine actually reads --
        seeded rows carry only {"fast":9,"slow":21} and omit qty and the
        spread gate. So the engine's own STRATEGIES list is treated as
        the source of truth for parameters and descriptions, and the DB
        supplies id/mode/tier. The client renders from this response
        alone, which removes the hardcoded duplicate list that used to
        claim methods were wired when the engine had no logic for them.
        """
        try:
            rows = conn.execute("SELECT * FROM strategies ORDER BY id").fetchall()
            items = [_row_to_dict(r) for r in rows]
        except Exception as e:
            return _err(h, "strategies failed: {}".format(e), 500)
        canonical = {}
        try:
            from engines.signals import STRATEGIES as _CANON
            for s in _CANON:
                canonical[s.get("name")] = s
        except Exception:
            canonical = {}
        for it in items:
            name = it.get("name", "")
            can = canonical.get(name)
            # expose params as a real object, not a string
            params = None
            if can is not None and isinstance(can.get("params"), dict):
                params = dict(can["params"])
            else:
                try:
                    params = json.loads(it.get("params_json") or "{}")
                    if not isinstance(params, dict):
                        params = {}
                except Exception:
                    params = {}
            it["params"] = params or {}
            if can is not None:
                it["description"] = can.get("description", "")
                if can.get("display_name"):
                    it["display_name"] = can["display_name"]
                if can.get("tier_required"):
                    it["tier_required"] = can["tier_required"]
            it.setdefault("description", "")
        user, _s = _get_user_and_session(conn, h)
        tier = _row_to_dict(user).get("tier", "Free") if user else "Free"
        try:
            from core.tiers import can_use_strategy
            for it in items:
                try:
                    it["allowed"] = bool(can_use_strategy(tier, it.get("name", "")))
                except Exception:
                    it["allowed"] = True
        except Exception:
            for it in items:
                it["allowed"] = True
        return _send_json(h, {"strategies": items, "tier": tier})

    # -- macro (FRED) ----------------------------------------------------
    #
    # Read-only and stored-data-only. `fetch` is a separate explicit POST,
    # because a GET that blocks on an upstream is the behaviour this project
    # has spent the session removing -- and FRED is a third-party host that
    # can be slow or down without any warning.
    def _macro(self, conn, h, qs):
        """GET /api/macro -- latest stored value per series + the regime.

        Returns `regime: null` rather than a default when nothing is stored
        or all of it is stale. See engines/macro.py for why a gate that
        silently defaults to neutral is worse than no gate.
        """
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        try:
            from data import fred
            from engines import macro as macro_engine
        except Exception as e:
            return _err(h, "macro unavailable: {}".format(e), 503)
        try:
            max_age = int(qs.get("max_age_days", [7])[0])
        except (TypeError, ValueError):
            max_age = 7
        series = fred.latest_stored(conn)
        reg = macro_engine.regime(conn, max_age_days=max_age)
        catalogue = [
            {"series_id": sid, "title": m["title"], "units": m["units"],
             "category": m["category"]}
            for sid, m in sorted(fred.SERIES.items())
        ]
        return _send_json(h, {
            "series": series,
            "catalogue": catalogue,
            "regime": reg["regime"],
            "confidence": reg["confidence"],
            "reason": reg["reason"],
            "inputs": reg["inputs"],
            "max_age_days": max_age,
            "source": "FRED (fredgraph.csv, keyless)",
            "disclaimer": ("Macro context only. Not an execution signal and "
                           "not investment advice."),
        })

    def _macro_series(self, conn, h, qs):
        """GET /api/macro/series?series=DGS10&limit=N -- stored history."""
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        try:
            from data import fred
        except Exception as e:
            return _err(h, "macro unavailable: {}".format(e), 503)
        series = (qs.get("series", qs.get("id", [""]))[0] or "").strip().upper()
        if not series:
            return _err(h, "series parameter required", 400)
        try:
            limit = int(qs.get("limit", ["250"])[0])
        except (TypeError, ValueError):
            limit = 250
        limit = max(1, min(limit, 5000))
        start = (qs.get("start", [""])[0] or "").strip() or None
        end = (qs.get("end", [""])[0] or "").strip() or None
        rows = fred.load_series(conn, series, limit=limit, start=start, end=end)
        return _send_json(h, {
            "series_id": series,
            "meta": fred.meta(series),
            "observations": rows,
            "count": len(rows),
            "stored_only": ("this endpoint never calls FRED; use "
                            "/api/macro/fetch to refresh"),
        })

    def _macro_fetch(self, conn, h):
        """POST /api/macro/fetch -- pull from FRED and persist.

        Admin-only. It writes to the shared database and makes outbound
        requests to a third party, so it is not something any authenticated
        user can trigger. FRED's CSV endpoint needs no key and no credential.
        """
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, _s):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        wanted = data.get("series")
        if isinstance(wanted, str):
            wanted = [wanted]
        wanted = [str(s).strip().upper() for s in (wanted or []) if str(s).strip()]
        try:
            from data import fred
        except Exception as e:
            return _err(h, "macro unavailable: {}".format(e), 503)
        unknown = [s for s in wanted if s not in fred.SERIES]
        if unknown:
            return _err(h, "unregistered series: %s (see /api/macro catalogue)"
                        % ", ".join(unknown), 400)
        batch = fred.fetch_many(wanted or None)
        stored = fred.persist_many(conn, batch)
        results = {}
        for sid, res in batch["results"].items():
            results[sid] = {"ok": res.get("ok"), "rows": len(res.get("rows") or []),
                            "missing": res.get("missing", 0),
                            "error": res.get("error", ""),
                            "url": res.get("url", "")}
        return _send_json(h, {
            "ok": batch["ok"], "count": batch["count"], "failed": batch["failed"],
            "stored_rows": stored["stored"], "results": results,
            "note": ("FRED CSV endpoint needs no API key. Its '.' missing "
                     "marker is dropped, never stored as zero."),
        })

    def _signals_preview(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        strategy = data.get("strategy", data.get("strategy_id", data.get("name", "")))
        symbol = str(data.get("symbol", "")).strip().upper()
        params = data.get("params", {})
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except Exception:
                params = {}
        # resolve strategy id -> name
        sname = strategy
        srow = None
        try:
            if isinstance(strategy, int) or (isinstance(strategy, str) and strategy.isdigit()):
                r = conn.execute("SELECT * FROM strategies WHERE id = ?",
                                 (int(strategy),)).fetchone()
                if r is not None:
                    srow = _row_to_dict(r)
                    sname = srow.get("name", "")
            elif strategy:
                r = conn.execute("SELECT * FROM strategies WHERE name = ?", (str(strategy),)).fetchone()
                if r is not None:
                    srow = _row_to_dict(r)
                    sname = srow.get("name", "")
        except Exception:
            pass
        if not sname or not symbol:
            return _err(h, "strategy and symbol required")
        # Tier gate first. Checking the stub flag before the entitlement
        # check let a Free user query a Pro strategy and get a 200 with
        # "stub" instead of the 403 that tells them to upgrade.
        ud = _row_to_dict(user)
        try:
            from core.tiers import require_strategy
            require_strategy(ud.get("tier", "Free"), sname)
        except PermissionError as e:
            return _err(h, str(e), 403)
        except ImportError:
            return _err(h, "tier entitlements unavailable", 503)
        if srow and str(srow.get("mode", "wired")) == "stub":
            return _send_json(h, {"signal": "flat", "side": None, "qty": None,
                                  "strategy": sname, "symbol": symbol,
                                  "reason": "no live logic for this method yet",
                                  "source": "stub", "stub": True})
        prev = _engine_preview(conn, sname, symbol, params or {})
        prev.setdefault("strategy", sname)
        prev.setdefault("symbol", symbol)
        # Macro context, attached rather than enforced.
        #
        # This reports the regime beside the signal; it does not suppress the
        # signal. A preview that silently returned "flat" because macro was
        # risk-off would be indistinguishable from a strategy that found no
        # setup, and nobody could tell which happened. Gating belongs at the
        # risk layer, where a reject is recorded in risk_events -- that is the
        # enforcement point, not a preview endpoint.
        try:
            from engines import macro as _macro_engine
            reg = _macro_engine.regime(conn)
            g = _macro_engine.gate(params or {}, reg)
            prev["macro"] = {"regime": reg["regime"],
                             "confidence": reg["confidence"],
                             "reason": reg["reason"],
                             "gate": {"allowed": g["allowed"],
                                      "reason": g["reason"]}}
        except Exception as e:
            prev["macro"] = {"regime": None, "confidence": 0.0,
                             "reason": "macro context unavailable: %s" % e,
                             "gate": {"allowed": True, "reason": "not applied"}}
        return _send_json(h, prev)

    # -- openterminal ---------------------------------------------------
    def _news(self, conn, h, qs):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        symbol = str((qs.get("symbol", [""])[0] or "")).strip().upper() or None
        try:
            limit = int(qs.get("limit", ["20"])[0])
        except (TypeError, ValueError):
            limit = 20
        try:
            from data.news import get_news
            return _send_json(h, get_news(symbol, limit))
        except Exception as e:
            return _send_json(h, {"items": [], "updated_at": 0,
                                  "stale": True, "symbol": symbol or "",
                                  "error": str(e)})

    def _status(self, conn, h):
        try:
            return _send_json(h, _status_payload(conn))
        except Exception as e:
            return _err(h, "status failed: {}".format(e), 500)

    def _terminal_command(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        cmd = str((data or {}).get("cmd", (data or {}).get("command", "")))
        if not cmd.strip():
            return _err(h, "cmd required")
        ud = _row_to_dict(user)
        try:
            from core.terminal import execute as _term_exec
            ok, output, tdata = _term_exec(conn, ud, cmd)
        except Exception as e:
            return _err(h, "terminal error: {}".format(e), 500)
        return _send_json(h, {"ok": bool(ok), "output": str(output),
                              "data": tdata})

    # -- tick stream gateway -------------------------------------------
    def _stream_status(self, conn, h):
        """Engine + NPU + micro-block telemetry for the status bar."""
        try:
            from ticks.engine import engine_enabled, get_engine
            from ticks.gateway import StreamGateway, cors_headers
            from ticks.microblock import get_worker
            engine = get_engine() if engine_enabled() else None
            gw = StreamGateway(engine, microblock=get_worker())
            st = gw.status()
            st["enabled"] = engine_enabled()
            try:
                from ticks.providers.registry import manager_from_env
                st["providers"] = manager_from_env().status()
            except Exception as e:
                st["providers"] = {"error": str(e)[:200]}
            if engine is None:
                st["stream"] = {"mode": "OFFLINE",
                                "note": "tick engine disabled (set "
                                        "MAFUTANI_TICKS_ENABLED=1)"}
            return _send_json(h, st, extra_headers=cors_headers(h))
        except Exception as e:
            return _err(h, "stream status failed: {}".format(e), 500)

    def _payment_route(self, conn, h):
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from payments.gateway import PaymentGateway
            gw = PaymentGateway()
            r = gw.route(data.get("currency", "USD"), data.get("amount", 0),
                         data.get("country"))
            return _send_json(h, r.to_dict())
        except Exception as e:
            return _err(h, "route failed: {}".format(e), 500)

    def _payment_create(self, conn, h):
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from payments.gateway import PaymentGateway
            gw = PaymentGateway()
            rec = gw.create_payment(data.get("amount", 0), data.get("currency", "USD"),
                                    data.get("destination", ""), data.get("country"),
                                    data.get("metadata"))
            return _send_json(h, rec, 201)
        except Exception as e:
            return _err(h, "create failed: {}".format(e), 500)

    def _payment_status(self, conn, h, path):
        pid = path.split("/api/payments/")[-1].strip("/")
        try:
            from payments.gateway import PaymentGateway
            gw = PaymentGateway()
            rec = gw.status(pid)
            if rec is None:
                return _err(h, "unknown payment", 404)
            return _send_json(h, rec)
        except Exception as e:
            return _err(h, "status failed: {}".format(e), 500)

    def _banking_tenant_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from banking.core import BankingModule
            bm = BankingModule()
            rec = bm.create_tenant(data.get("name", "bank"), data.get("tier", "standard"),
                                   data.get("country"))
            return _send_json(h, rec, 201)
        except Exception as e:
            return _err(h, "tenant create failed: {}".format(e), 500)

    def _banking_compliance(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from banking.core import BankingModule
            bm = BankingModule()
            res = bm.compliance_check(data.get("tenant"), data.get("kind", "transaction"),
                                     data.get("payload"))
            return _send_json(h, res)
        except Exception as e:
            return _err(h, "compliance failed: {}".format(e), 500)

    def _banking_reconcile(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from banking.core import BankingModule
            bm = BankingModule()
            rec = bm.reconcile(data.get("tenant"), data.get("account"),
                               data.get("expected", 0), data.get("actual", 0))
            return _send_json(h, rec)
        except Exception as e:
            return _err(h, "reconcile failed: {}".format(e), 500)

    def _banking_audit(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        qs = getattr(h, "path", "") or ""
        try:
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(qs).query)
            tenant = (q.get("tenant") or [None])[0]
            limit = int((q.get("limit") or ["1000"])[0])
        except Exception:
            tenant = None
            limit = 1000
        # TODO: enforce tenant scoping when user->tenant mapping is available
        try:
            from banking.core import BankingModule
            bm = BankingModule()
            return _send_json(h, {"audit": bm.audit_export(tenant, limit)})
        except Exception as e:
            return _err(h, "audit failed: {}".format(e), 500)

    def _iot_register(self, conn, h):
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from iot.core import IoTModule
            m = IoTModule()
            rec = m.register_device(data.get("device_id"), data.get("kind", "sensor"),
                                    data.get("pubkey"), data.get("metadata"))
            return _send_json(h, rec, 201)
        except ValueError as e:
            return _err(h, str(e), 409)
        except Exception as e:
            return _err(h, "register failed: {}".format(e), 500)

    def _iot_telemetry(self, conn, h):
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from iot.core import IoTModule
            m = IoTModule()
            device_id = data.get("device_id")
            if not device_id or device_id not in m.devices:
                return _err(h, "unknown device; register first", 404)
            res = m.ingest_telemetry(device_id, data.get("payload", {}),
                                     data.get("signature"))
            return _send_json(h, res, 201 if res.get("ok") else 400)
        except Exception as e:
            return _err(h, "telemetry failed: {}".format(e), 500)

    def _iot_attest(self, conn, h):
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from iot.core import IoTModule
            m = IoTModule()
            device_id = data.get("device_id")
            if not device_id or device_id not in m.devices:
                return _err(h, "unknown device; register first", 404)
            res = m.attestation(device_id, data.get("nonce"),
                                data.get("signature"))
            return _send_json(h, res)
        except Exception as e:
            return _err(h, "attest failed: {}".format(e), 500)

    def _stream_replay(self, conn, h):
        """Swap the engine onto a JSONL tick tape (auth + CSRF)."""
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        path = str((data or {}).get("path", "")).strip()
        if not path:
            return _err(h, "path required")
        if "/" not in path and "\\" not in path:
            # Relative names resolve under data/tapes/; confinement is
            # enforced again inside the tape loader (safe_tape_path).
            import os as _os
            path = _os.path.join("data", "tapes", path)
        try:
            from ticks.engine import engine_enabled, get_engine
            from ticks.gateway import StreamGateway
            if not engine_enabled():
                return _err(h, "tick engine disabled", 409)
            gw = StreamGateway(get_engine())
            ok, msg = gw.start_replay(path,
                                      realtime=bool((data or {}).get(
                                          "realtime", False)))
            return _send_json(h, {"ok": ok, "message": msg},
                              200 if ok else 409)
        except ValueError as e:
            # safe_tape_path refused the location: an explicit 403, not
            # an internal error.
            return _err(h, "tape path refused: {}".format(e), 403)
        except Exception as e:
            return _err(h, "replay failed: {}".format(e), 500)

    def _stream_checkpoints(self, conn, h):
        """Self-hosted twin of the Netlify checkpoint endpoint.

        Accepts aggregated candle batches from the edge node and upserts
        them into the local candles_1m table -- the same aggregation the
        hosted deployment performs into Neon, so an edge node can point
        MAFUTANI_CHECKPOINT_URL at either deployment unchanged.
        Operator-token gated (constant-time compare).
        """
        import hmac as _hmac
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        expected = str(os.environ.get("MAFUTANI_CHECKPOINT_TOKEN", ""))
        if not expected:
            return _err(h, "checkpoint ingestion not configured", 404)
        supplied = str((data or {}).get("token", ""))
        if not _hmac.compare_digest(expected, supplied):
            return _err(h, "bad token", 403)
        candles = (data or {}).get("candles") or []
        if not isinstance(candles, list) or not candles:
            return _send_json(h, {"ok": True, "upserted": 0})
        if len(candles) > 5000:
            return _err(h, "too many candles in one batch", 400)
        upserted = 0
        for c in candles[:5000]:
            try:
                conn.execute(
                    "INSERT INTO candles_1m (symbol, ts, open, high, low,"
                    " close, volume, source) VALUES (?,?,?,?,?,?,?, 'ticks')"
                    " ON CONFLICT(symbol, ts) DO UPDATE SET"
                    " open = excluded.open, high = excluded.high,"
                    " low = excluded.low, close = excluded.close,"
                    " volume = excluded.volume, source = 'ticks'",
                    (str(c.get("symbol") or "").upper(),
                     int(c.get("ts") or 0), float(c.get("open") or 0),
                     float(c.get("high") or 0), float(c.get("low") or 0),
                     float(c.get("close") or 0), float(c.get("volume") or 0)))
                upserted += 1
            except Exception:
                continue
        conn.commit()
        return _send_json(h, {"ok": True, "upserted": upserted})

    # -- PiNet cluster ----------------------------------------------------
    @staticmethod
    def _cluster_token_ok(h, data=None):
        """Worker auth: the global cluster shared secret
        (MAFUTANI_CLUSTER_TOKEN), or a per-member bearer token issued by
        an invite redemption (onboarding without a shared secret).
        Absence of both means worker endpoints are indistinguishable from
        missing routes for anonymous callers."""
        import hmac as _hmac
        expected = os.environ.get("MAFUTANI_CLUSTER_TOKEN", "")
        if expected:
            supplied = (h.headers.get("X-Mafutani-Token", "")
                        if hasattr(h, "headers") else "")
            if _hmac.compare_digest(expected, supplied):
                return True
        # Per-member bearer token: X-Member-Id + X-Member-Token headers
        # (or Authorization: Bearer), with member_id echoed in the body.
        member_id = ""
        if isinstance(data, dict):
            member_id = str(data.get("member_id") or "")
        if hasattr(h, "headers"):
            member_id = member_id or str(h.headers.get("X-Member-Id", ""))
            token = (h.headers.get("X-Member-Token", "")
                     or str(h.headers.get("Authorization", ""))
                     .replace("Bearer", "").strip())
        else:
            token = ""
        if member_id and token:
            try:
                from node.cluster import get_registry
                return bool(get_registry().verify_member_token(
                    member_id, token))
            except Exception:
                return False
        return False

    def _cluster_status(self, h):
        try:
            from node.cluster import get_registry
            return _send_json(h, get_registry().status())
        except Exception as e:
            return _err(h, "cluster unavailable: {}".format(e), 500)

    def _cluster_enroll(self, conn, h):
        """Enroll this device (auth + CSRF, or cluster token for workers).
        Authenticated enrolls link the device to the account so its
        capture credit appears in the user's earnings view."""
        worker_ok = self._cluster_token_ok(h)
        user_id = None
        if not worker_ok:
            user, sess = self._require_user(conn, h)
            if user is None:
                return True
            if not self._require_csrf(conn, h, sess):
                return True
            user_id = _row_to_dict(user).get("id")
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from node import attestation as _att
            from node.cluster import get_registry
            client = {"ua_class": _att.classify_ua(
                h.headers.get("User-Agent", "") if hasattr(h, "headers")
                else "")}
            att = data.get("attestation") or {}
            if not isinstance(att, dict):
                att = {}
            att.update(client)
            member_id, row = get_registry().enroll(
                data.get("name") or "device",
                device_class=data.get("device_class"),
                cluster_id=data.get("cluster_id") or "",
                attestation=att, user_id=user_id)
            return _send_json(h, {"ok": True, "member_id": member_id,
                                  "member": row})
        except Exception as e:
            return _err(h, "enroll failed: {}".format(e), 500)

    def _cluster_job(self, conn, h):
        """Current share job (auth'd session OR cluster/member token --
        workers fetch their work here)."""
        worker_ok = self._cluster_token_ok(h)
        if not worker_ok:
            user, _sess = self._require_user(conn, h)
            if user is None:
                return True
        try:
            from node.cluster import get_registry
            reg = get_registry()
            job = reg.current_job()
            if job is None:
                try:
                    job = reg.publish_job()
                except Exception as e:
                    return _err(h, "no job available: {}".format(e), 409)
            return _send_json(h, {"ok": True, "job": job})
        except Exception as e:
            return _err(h, "job failed: {}".format(e), 500)

    def _cluster_share(self, conn, h):
        """Submit a share (auth + CSRF, or cluster/member token).
        Verified with the chain's own SHAKE256 PoW server-side -- clients
        can never fake a share."""
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        worker_ok = self._cluster_token_ok(h, data)
        if not worker_ok:
            user, sess = self._require_user(conn, h)
            if user is None:
                return True
            if not self._require_csrf(conn, h, sess):
                return True
        try:
            from node.cluster import get_registry
            res = get_registry().submit_share(
                data.get("job_id"), data.get("member_id"),
                data.get("nonce"))
            if not res.get("ok"):
                return _send_json(h, res, 400)
            return _send_json(h, res)
        except Exception as e:
            return _err(h, "share rejected: {}".format(e), 400)

    def _cluster_report(self, h):
        """Worker telemetry heartbeat (cluster or member token)."""
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        if not self._cluster_token_ok(h, data):
            return _err(h, "not found", 404)
        member_id = str(data.get("member_id", ""))
        if not member_id:
            return _err(h, "member_id required", 400)
        try:
            from node.cluster import get_registry
            row = get_registry().report(member_id, data.get("telemetry") or {})
            if row is None:
                return _err(h, "unknown member", 404)
            return _send_json(h, {"ok": True, "member": row})
        except Exception as e:
            return _err(h, "report failed: {}".format(e), 500)

    def _cluster_control(self, conn, h, action):
        """Admin-only start/stop of cluster mining."""
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        try:
            from ticks.microblock import get_worker
            worker = get_worker()
            st = worker.start() if action == "start" else worker.stop()
            return _send_json(h, {"ok": True, "action": action,
                                  "status": st})
        except Exception as e:
            return _err(h, "cluster {} failed: {}".format(e, action), 500)

    def _cluster_invite_create(self, conn, h):
        """Admin: issue a one-time onboarding invite token.

        The plaintext token is returned exactly once (only its hash is
        stored). Hand it to the Pi owner; they run the one-command
        onboarding script, which redeems it for a per-member bearer
        token -- no shared cluster secret ever changes hands."""
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from node.cluster import get_registry
            inv = get_registry().create_invite(
                cluster_id=data.get("cluster_id", ""),
                max_uses=data.get("max_uses", 1),
                ttl_s=data.get("ttl_s", 86400),
                created_by=str(_row_to_dict(user).get("email") or ""))
            return _send_json(h, {"ok": True, **inv})
        except Exception as e:
            return _err(h, "invite failed: {}".format(e), 500)

    def _cluster_invites_list(self, conn, h):
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        try:
            from node.cluster import get_registry
            return _send_json(h, {"invites": get_registry().invites()})
        except Exception as e:
            return _err(h, "invites failed: {}".format(e), 500)

    def _cluster_redeem(self, conn, h):
        """Public onboarding endpoint: the invite token IS the
        credential. Redeems into membership + a per-member bearer token
        (shown exactly once). Rate-limit the path so invite tokens cannot
        be brute-forced (they are 192-bit random values; the limit is a
        backstop, not the defense)."""
        try:
            from core.rate_limit import RateLimiter
            key = "cluster-redeem:{}".format(
                h.headers.get("X-Forwarded-For", "") if hasattr(h, "headers")
                else "")
            if not RateLimiter(10).allowed(key or "local", 10):
                return _err(h, "rate limited", 429)
        except Exception:
            pass
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        token = str(data.get("invite_token") or "")
        if not token:
            return _err(h, "invite_token required", 400)
        try:
            from node.cluster import get_registry
            mid, member_token, member = get_registry().redeem_invite(
                token, name=data.get("name", "device"),
                attestation=data.get("attestation") or {},
                member_id=data.get("member_id"))
            return _send_json(h, {
                "ok": True, "member_id": mid,
                "member_token": member_token,
                "member": member,
                "note": ("Member token shown once; send it with "
                         "X-Member-Id/X-Member-Token on worker calls."),
            })
        except Exception as e:
            return _err(h, "redeem failed: {}".format(e), 403)

    def _cluster_token_revoke(self, conn, h):
        """Admin: revoke one member's bearer token (kick a Pi without
        touching the rest of the cluster)."""
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        member_id = str((data or {}).get("member_id", ""))
        if not member_id:
            return _err(h, "member_id required", 400)
        try:
            from node.cluster import get_registry
            get_registry().revoke_member_token(member_id)
            return _send_json(h, {"ok": True, "member_id": member_id})
        except Exception as e:
            return _err(h, "revoke failed: {}".format(e), 500)

    def _cluster_rewards(self, h):
        """Public: which machines earn which block-reward weights. This
        is the transparency surface users see before buying hardware."""
        try:
            from node.cluster import reward_matrix, get_registry
            return _send_json(h, {
                "reward_matrix": reward_matrix(),
                "live": get_registry().status(),
            })
        except Exception as e:
            return _err(h, "rewards unavailable: {}".format(e), 500)

    def _referrals_me(self, conn, h):
        """Any tier: show my referral code + MFT commission ledger."""
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        try:
            from core.referrals import referral_info
            return _send_json(h, referral_info(conn, _row_to_dict(user)
                                               .get("id")))
        except Exception as e:
            return _err(h, "referrals failed: {}".format(e), 500)

    def _referrals_admin_list(self, conn, h):
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        try:
            from core.referrals import list_commissions
            return _send_json(h, {"commissions":
                                  list_commissions(conn)})
        except Exception as e:
            return _err(h, "referrals failed: {}".format(e), 500)

    def _referrals_admin_settle(self, conn, h, path):
        """Admin: settle a commission (bookkeeping; the MFT transfer
        itself goes through the ordinary wallet path with its own
        confirmations)."""
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        try:
            cid = int(path.rstrip("/").split("/")[-1])
        except (IndexError, ValueError):
            return _err(h, "bad commission id", 400)
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from core.referrals import settle, settle_with_mft
            outcome = data.get("outcome", "paid")
            if outcome == "pay_mft":
                # Actually PAY the commission in MFT: treasury wallet ->
                # referee's chain wallet, mined in a small block, then
                # marked paid with the txid.
                ok, payload = settle_with_mft(conn, cid,
                                              treasury_wallet=data.get(
                                                  "treasury_wallet"))
                if not ok:
                    return _send_json(h, payload, 409)
                return _send_json(h, {"ok": True, "commission": payload})
            row = settle(conn, cid, outcome=outcome,
                         note=data.get("note", ""))
            if row is None:
                return _err(h, "unknown commission", 404)
            return _send_json(h, {"ok": True, "commission": row})
        except Exception as e:
            return _err(h, "settle failed: {}".format(e), 400)

    # -- MFT faucet ------------------------------------------------------
    def _faucet_status(self, conn, h, qs):
        try:
            from core.faucet import status as _faucet_status
            address = (qs.get("address") or [None])[0]
            return _send_json(h, _faucet_status(
                conn, address=address, ip=_client_ip(h)))
        except Exception as e:
            return _err(h, "faucet status failed: {}".format(e), 500)

    def _faucet_claim(self, conn, h):
        """Claim an MFT drop. Authenticated + CSRF (signup is free and
        the referral flow wants accounts anyway); per-address cooldown,
        per-IP daily cap and a global daily cap are enforced in
        core/faucet.py. The drop is mined through the ordinary chain
        path -- the faucet never mints."""
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        body, err = _read_json(h)
        if err:
            return _err(h, err, 400)
        address = str((body or {}).get("address") or "").strip()
        if not address:
            return _err(h, "address required (mft1...)", 400)
        try:
            from core.faucet import claim as _faucet_claim
            ok, payload = _faucet_claim(conn, address, ip=_client_ip(h))
            if not ok:
                return _send_json(h, payload, 429 if "cooldown" in
                                  str(payload.get("error", "")).lower()
                                  or "cap" in str(payload.get(
                                      "error", "")).lower() else 400)
            ud = _row_to_dict(user)
            _audit(conn, ud.get("id"), "faucet.claim",
                   ud.get("tier", ""), "chain",
                   {"address": address[:16], "txid": payload.get("txid")})
            return _send_json(h, {"ok": True, **payload})
        except Exception as e:
            return _err(h, "faucet claim failed: {}".format(e), 500)

    def _faucet_wallet_create(self, conn, h):
        """Admin: create the dedicated faucet wallet (data/wallets/
        faucet.json). The faucet stays OFF until MAFUTANI_FAUCET_ENABLED=1
        is set -- creating the wallet alone changes nothing."""
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        try:
            from core.faucet import faucet_wallet_path
            fpath = faucet_wallet_path()
            if os.path.isfile(fpath):
                return _err(h, "faucet wallet already exists", 409)
            parent = os.path.dirname(os.path.abspath(fpath))
            if parent and not os.path.exists(parent):
                os.makedirs(parent, exist_ok=True)
            from chain.wallet import Wallet
            w = Wallet.create(fpath)
            _audit(conn, _row_to_dict(user).get("id"), "faucet.wallet",
                   "Admin", "chain",
                   {"address": (w.address or "")[:16]})
            return _send_json(h, {"ok": True, "address": w.address,
                                  "note": ("Set MAFUTANI_FAUCET_ENABLED=1 "
                                           "and restart to enable drops.")})
        except Exception as e:
            return _err(h, "faucet wallet create failed: {}".format(e), 500)

    def _faucet_claims_list(self, conn, h):
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        try:
            from core.faucet import claims as _faucet_claims
            return _send_json(h, {"claims": _faucet_claims(conn)})
        except Exception as e:
            return _err(h, "faucet claims failed: {}".format(e), 500)

    # -- securities & accounting -----------------------------------------
    @staticmethod
    def _skill_level(conn, h, qs=None):
        """View tier for accounting surfaces: query `level` (clamped 1..5)
        overrides the tier default (Admin/Institutional -> 5, Pro -> 4,
        Free -> 1). A view gate, not a permission gate."""
        qs = qs or {}
        try:
            lvl = int((qs.get("level") or [None])[0])
            return max(1, min(5, lvl))
        except (TypeError, ValueError):
            pass
        try:
            from routes import _get_user_and_session
            user, _sess = _get_user_and_session(conn, h)
            tier = str(_row_to_dict(user).get("tier", "Free")) if user \
                else "Free"
        except Exception:
            tier = "Free"
        if tier in ("Admin", "Institutional"):
            return 5
        if tier == "Pro":
            return 4
        return 1

    def _securities_overview(self, h):
        try:
            from securities import nse, skill, treasury
            from securities.cdsc import get_depository
            from securities.accounting import get_engine
            return _send_json(h, {
                "cdsc": get_depository().status(),
                "accounting": {"trial": get_engine().trial_balance()},
                "skill_levels": skill.describe(),
                "nse": {"catalogue": nse.catalogue(),
                        "note": nse.note()},
                "treasury": treasury.instrument_note(),
            })
        except Exception as e:
            return _err(h, "securities overview failed: {}".format(e), 500)

    def _securities_cds_list(self, h, qs):
        try:
            from securities.cdsc import get_depository
            return _send_json(h, {"accounts": get_depository().accounts()})
        except Exception as e:
            return _err(h, "cds list failed: {}".format(e), 500)

    def _securities_cds_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from securities.cdsc import get_depository
            row = get_depository().add_account(
                data.get("number"), data.get("name"),
                investor_type=data.get("investor_type", "retail"),
                broker_code=data.get("broker_code", ""),
                details=data.get("details"))
            return _send_json(h, {"ok": True, "account": row})
        except Exception as e:
            return _err(h, "cds account create failed: {}".format(e), 400)

    def _securities_orders_list(self, conn, h, qs):
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        try:
            from securities.cdsc import get_depository
            acct = (qs.get("cds_account") or [None])[0]
            return _send_json(h, {"orders": get_depository().orders(
                cds_account=acct)})
        except Exception as e:
            return _err(h, "orders list failed: {}".format(e), 500)

    def _securities_order_place(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from securities.cdsc import get_depository
            row = get_depository().place_order(
                data.get("cds_account"), data.get("symbol"),
                data.get("side"), data.get("qty"), data.get("price"),
                instrument_class=data.get("instrument_class", "equity"),
                ref=data.get("ref", ""))
            return _send_json(h, {"ok": True, "order": row})
        except Exception as e:
            return _err(h, "order failed: {}".format(e), 400)

    def _securities_order_state(self, conn, h, path):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        try:
            order_id = int(path.rstrip("/").split("/")[-2])
        except (IndexError, ValueError):
            return _err(h, "bad order id", 400)
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        try:
            from securities.cdsc import get_depository
            row = get_depository().set_order_state(
                order_id, (data or {}).get("state"))
            return _send_json(h, {"ok": True, "order": row})
        except Exception as e:
            return _err(h, "order state failed: {}".format(e), 400)

    def _securities_settlements(self, conn, h, qs):
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        try:
            from securities.cdsc import get_depository
            state = (qs.get("state") or [None])[0]
            return _send_json(h, {"settlements": get_depository().settlements(
                state=state)})
        except Exception as e:
            return _err(h, "settlements failed: {}".format(e), 500)

    def _securities_settle(self, conn, h, path):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        try:
            sid = int(path.rstrip("/").split("/")[-1])
        except (IndexError, ValueError):
            return _err(h, "bad settlement id", 400)
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from securities.cdsc import get_depository
            row = get_depository().settle(
                sid, outcome=data.get("outcome", "settled"),
                notes=data.get("notes", ""))
            return _send_json(h, {"ok": True, "settlement": row})
        except Exception as e:
            return _err(h, "settle failed: {}".format(e), 400)

    def _securities_ca_list(self, h, qs):
        try:
            from securities.cdsc import get_depository
            sym = (qs.get("symbol") or [None])[0]
            return _send_json(h, {"actions": get_depository()
                                  .corporate_actions(symbol=sym)})
        except Exception as e:
            return _err(h, "corporate actions failed: {}".format(e), 500)

    def _securities_ca_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from securities.cdsc import get_depository
            row = get_depository().add_corporate_action(
                data.get("symbol"), data.get("kind"), data.get("ex_date"),
                data.get("record_date"), ratio=data.get("ratio", ""),
                amount=data.get("amount", 0.0),
                currency=data.get("currency", "KES"),
                details=data.get("details"))
            return _send_json(h, {"ok": True, "action": row})
        except Exception as e:
            return _err(h, "corporate action failed: {}".format(e), 400)

    def _securities_treasury_price(self, h, qs):
        """Public pure-math pricing: tbill or bond."""
        try:
            from securities import treasury as t
            kind = str((qs.get("kind") or ["tbill"])[0]).lower()
            if kind == "tbill":
                rate = float((qs.get("rate") or [0])[0])
                days = int((qs.get("days") or [91])[0])
                basis = str((qs.get("basis") or ["true_yield"])[0])
                price = t.tbill_price(rate, days, basis=basis)
                return _send_json(h, {"kind": "tbill", "rate": rate,
                                      "days": days, "basis": basis,
                                      "price_per_100": price,
                                      "yield_from_price":
                                          t.tbill_yield(price, days,
                                                        basis=basis)})
            if kind == "bond":
                coupon = float((qs.get("coupon") or [0])[0])
                years = float((qs.get("years") or [1])[0])
                if (qs.get("rate") or [None])[0] is not None:
                    rate = float((qs.get("rate") or [0])[0])
                    return _send_json(h, {"kind": "bond", "coupon": coupon,
                                          "years": years, "rate": rate,
                                          "clean_price": t.bond_price(
                                              rate, coupon, years)})
                price = float((qs.get("price") or [0])[0])
                return _send_json(h, {"kind": "bond", "coupon": coupon,
                                      "years": years, "price": price,
                                      "ytm": t.bond_yield(
                                          price, coupon, years)})
            return _err(h, "kind must be tbill|bond", 400)
        except Exception as e:
            return _err(h, "treasury price failed: {}".format(e), 400)

    def _securities_accounting_overview(self, conn, h, qs):
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        lvl = self._skill_level(conn, h, qs)
        try:
            from securities import skill
            from securities.accounting import get_engine
            eng = get_engine()
            out = {"level": lvl, "levels": skill.describe(),
                   "accounts": eng.accounts()}
            if skill.allowed(lvl, "trial_balance"):
                out["trial_balance"] = eng.trial_balance()
            if skill.allowed(lvl, "profit_and_loss"):
                out["profit_and_loss"] = eng.profit_and_loss()
            if skill.allowed(lvl, "balance_sheet"):
                out["balance_sheet"] = eng.balance_sheet()
            if skill.allowed(lvl, "journal"):
                out["journals"] = eng.journals(limit=50)
            return _send_json(h, out)
        except Exception as e:
            return _err(h, "accounting overview failed: {}".format(e), 500)

    def _securities_invoices_list(self, conn, h):
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        try:
            from securities.accounting import get_engine
            return _send_json(h, {"invoices": get_engine().invoices()})
        except Exception as e:
            return _err(h, "invoices failed: {}".format(e), 500)

    def _securities_invoice_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from securities.accounting import get_engine
            ud = _row_to_dict(user)
            inv = get_engine().create_invoice(
                data.get("customer"), data.get("items") or [],
                due_days=data.get("due_days", 14),
                vat_rate=data.get("vat_rate"),
                operator=str(ud.get("email") or ""),
                notes=data.get("notes", ""),
                customer_ref=data.get("customer_ref", ""))
            return _send_json(h, {"ok": True, "invoice": inv})
        except Exception as e:
            return _err(h, "invoice failed: {}".format(e), 400)

    def _securities_receipts_list(self, conn, h):
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        try:
            from securities.accounting import get_engine
            return _send_json(h, {"receipts": get_engine().receipts()})
        except Exception as e:
            return _err(h, "receipts failed: {}".format(e), 500)

    def _securities_receipt_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from securities.accounting import get_engine
            ud = _row_to_dict(user)
            rcp = get_engine().create_receipt(
                data.get("invoice_number"), data.get("amount"),
                method=data.get("method", "cash"),
                operator=str(ud.get("email") or ""))
            return _send_json(h, {"ok": True, "receipt": rcp})
        except Exception as e:
            return _err(h, "receipt failed: {}".format(e), 400)

    def _securities_ledger(self, conn, h, path):
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        code = path.rstrip("/").split("/")[-1]
        try:
            from securities import skill
            from securities.accounting import get_engine
            lvl = self._skill_level(conn, h)
            if not skill.allowed(lvl, "ledger"):
                return _err(h, "ledger requires skill level 2+ "
                              "(pass ?level=2..5)", 403)
            return _send_json(h, get_engine().ledger(code))
        except Exception as e:
            return _err(h, "ledger failed: {}".format(e), 400)

    def _securities_report(self, conn, h, path):
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        report = path.rstrip("/").split("/")[-1]
        try:
            from securities import skill
            from securities.accounting import get_engine
            eng = get_engine()
            lvl = self._skill_level(conn, h)
            if report == "trial_balance":
                if not skill.allowed(lvl, "trial_balance"):
                    return _err(h, "requires skill level 3+", 403)
                return _send_json(h, eng.trial_balance())
            if report == "profit_and_loss":
                if not skill.allowed(lvl, "profit_and_loss"):
                    return _err(h, "requires skill level 4+", 403)
                return _send_json(h, eng.profit_and_loss())
            if report == "balance_sheet":
                if not skill.allowed(lvl, "balance_sheet"):
                    return _err(h, "requires skill level 4+", 403)
                return _send_json(h, eng.balance_sheet())
            if report == "journals":
                if not skill.allowed(lvl, "journal"):
                    return _err(h, "requires skill level 2+", 403)
                return _send_json(h, {"journals": eng.journals()})
            return _err(h, "unknown report '{}'".format(report), 404)
        except Exception as e:
            return _err(h, "report failed: {}".format(e), 400)

    def _securities_document(self, conn, h, qs, path):
        """Rendered invoice/receipt (text or html)."""
        try:
            from securities.accounting import get_engine
            from securities import documents as docs
        except Exception as e:
            return _err(h, "documents unavailable: {}".format(e), 500)
        parts = [p for p in path.split("/") if p]
        if len(parts) < 4:
            return _err(h, "bad document path (use /documents/"
                          "{invoice|receipt}/<number>)", 400)
        kind, number = parts[3], parts[4]
        fmt = str((qs.get("fmt") or ["text"])[0])
        if kind == "invoice":
            inv = get_engine().invoice(number)
            if inv is None:
                return _err(h, "invoice not found", 404)
            text = docs.render_invoice(inv, fmt=fmt)
        elif kind == "receipt":
            rcp = get_engine().receipt(number)
            if rcp is None:
                return _err(h, "receipt not found", 404)
            text = docs.render_receipt(rcp, fmt=fmt)
        else:
            return _err(h, "document kind must be invoice|receipt", 400)
        if fmt == "html":
            return _send_json(h, {"html": text}, 200,
                              extra_headers={"Content-Type":
                                             "text/html; charset=utf-8"})
        return _send_json(h, {"text": text})

    # -- broker layer ---------------------------------------------------
    def _brokers_list(self, conn, h):
        """Which brokers/venues are available, and what is safe right now.

        Never returns credential material -- only whether credentials are
        present and a non-reversible fingerprint, so an operator can
        confirm *which* key is configured without it ever leaving the host.

        Credential status is reported *per venue*. A single global status
        would hide the case that matters most in a multi-venue deployment:
        one venue configured and another silently borrowing its key.
        """
        try:
            from brokers import (available, describe, list_profiles,
                                 live_trading_enabled)
            from brokers.registry import credential_status
        except Exception as e:
            return _err(h, "broker layer unavailable: {}".format(e), 503)
        venues = []
        for name in available():
            try:
                status = credential_status(name)
            except Exception as e:
                status = {"venue": name, "configured": False,
                          "error": str(e)}
            venues.append(status)
        return _send_json(h, {
            "brokers": describe(),
            "profiles": list_profiles(),
            "credentials": {
                # Per-venue status. `any_configured` is a convenience
                # for a UI badge; the venues array is the truth.
                "venues": venues,
                "any_configured": any(v.get("configured") for v in venues),
            },
            "live_trading_enabled": live_trading_enabled(),
            "default": "paper",
            "notes": (
                "Paper is the default and is never live. A live venue "
                "additionally requires LIVE_TRADING_ENABLED=1, a tier with "
                "live_enabled, and an explicit confirm:true on the "
                "request. Broker commands over HTTP are never armed, so "
                "live trading is only reachable from an interactive "
                "session that typed `arm yes`."),
        })

    def _broker_command(self, conn, h):
        """Run one broker command from the UI/terminal.

        A fresh, never-armed `BrokerSession` is built per request, so the
        interactive `arm` gate can never be satisfied over HTTP. Live
        venues are therefore unreachable here unless the caller passes
        `confirm: true` *and* every other live gate passes, which is
        checked again inside the adapter.
        """
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        name = str(data.get("broker", "paper")).strip().lower() or "paper"
        cmd = str(data.get("cmd", data.get("command", "")))
        if not cmd.strip():
            return _err(h, "cmd required")
        ud = _row_to_dict(user)
        try:
            result = self._run_broker_command(conn, ud, name, cmd, data)
        except Exception as e:
            return _err(h, "broker error: {}".format(e), 500)
        return _send_json(h, result)

    def _run_broker_command(self, conn, ud, name, cmd, data=None):
        """Build a broker, run one command, return a JSON-safe payload.

        Shared with the terminal so both surfaces behave identically.
        """
        from brokers import get_broker, BrokerSession, BrokerError
        from brokers.base import live_trading_enabled, assert_live_allowed

        data = data or {}
        # A venue is only ever constructed as live when the caller says so
        # explicitly AND the environment allows it. `confirm` is read from
        # the request body, never from the command string.
        wants_live = bool(data.get("live"))
        if wants_live:
            # Fail loudly rather than silently downgrading to a simulated
            # venue: a caller who believes they are trading live and is
            # actually filling against paper data is the single most
            # dangerous outcome this layer could produce.
            try:
                assert_live_allowed(
                    name,
                    confirm=bool(data.get("confirm")),
                    tier_live_enabled=self._tier_live_enabled(conn, ud),
                )
            except BrokerError as e:
                return {"ok": False, "broker": name, "live": False,
                        "output": "live refused: {}".format(e),
                        "events": []}
        live = wants_live
        try:
            broker = get_broker(
                name,
                conn=conn,
                user_id=ud.get("id"),
                user=ud,
                live=live,
                confirm=bool(data.get("confirm")),
                tier_live_enabled=self._tier_live_enabled(conn, ud),
            )
        except BrokerError as e:
            return {"ok": False, "broker": name, "output": str(e),
                    "events": []}
        if live and not getattr(broker, "is_live", False):
            # Paper can never be live; never let a caller believe otherwise.
            return {"ok": False, "broker": name, "live": False,
                    "output": "live refused: {} is a simulated venue".format(
                        broker.venue),
                    "events": []}

        events = []
        session = BrokerSession(broker, on_event=events.append)
        # Never armed over HTTP: `arm` is refused unless the operator is
        # sitting in the interactive session and the env allows it.
        session._armed_until = 0.0
        output = session.handle(cmd)
        lowered = output.lower()
        ok = not (lowered.startswith("broker error")
                  or lowered.startswith("error:")
                  or lowered.startswith("invalid:"))
        return {
            "ok": ok,
            "broker": broker.name,
            "venue": broker.venue,
            "live": bool(broker.is_live),
            "output": str(output),
            "events": events,
            "health": broker.health(),
        }

    def _tier_live_enabled(self, conn, ud):
        """Whether this user's tier permits live trading (fail closed)."""
        try:
            row = conn.execute("SELECT live_enabled FROM tiers WHERE name = ?",
                               (ud.get("tier", "Free"),)).fetchone()
            return bool(row["live_enabled"]) if row is not None else False
        except Exception:
            return False

    # -- backtests ------------------------------------------------------
    def _arbitrage(self, conn, h, qs):
        """GET /api/arbitrage -- cross-venue / triangular / FX / commodity.

        Session required (the scan reveals which venues this deployment
        watches and what each is quoting) and Pro-tier required, because
        a free scan is a free feed of the whole venue map.

        Read-only. It never places an order: an edge is an observation
        about two books, and turning it into a trade is a separate,
        individually risk-checked decision via POST /api/orders.
        """
        user, _sess = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        try:
            from core.tiers import require_entitlement
            require_entitlement(ud.get("tier", "Free"), "arbitrage")
        except PermissionError as e:
            return _err(h, str(e), 403)
        except ImportError:
            return _err(h, "tier entitlements unavailable", 503)
        asset_class = (qs.get("asset_class", ["all"])[0] or "all").strip().lower()
        symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
        min_edge = qs.get("min_edge_bps", [None])[0]
        size = qs.get("size", [None])[0]
        try:
            payload = _engine_arbitrage(conn, ud, asset_class=asset_class,
                                        symbol=symbol, min_edge_bps=min_edge,
                                        size=size)
        except Exception as e:
            return _err(h, "arbitrage scan failed: {}".format(e), 500)
        payload["disclaimer"] = (
            "Edges are net of two legs of taker fees and are observations, "
            "not executions. Paper trading only. Not financial advice.")
        return _send_json(h, payload)

    def _arbitrage_venues(self, conn, h):
        """GET /api/arbitrage/venues -- the venue registry + fee schedule.

        Public and unauthenticated, unlike the scan itself: it is static
        configuration (venue names, asset class, taker fee in bps) with
        no prices and no user data. The UI needs it to render a fee
        footnote, and an unauthenticated page should not have to fake
        one.
        """
        try:
            from data.venuebooks import all_venues
            return _send_json(h, {"venues": all_venues()})
        except Exception as e:
            return _err(h, "venue registry unavailable: {}".format(e), 503)

    # -- CFTC Commitments of Traders -------------------------------------
    #
    # Weekly positioning, published three days after the Tuesday it
    # describes. This is not a price feed: every response carries the
    # report date and its age, because a COT number read on Monday
    # describes a market as it stood nine days earlier and treating it as
    # current is the fastest way to draw a wrong conclusion from correct
    # data.
    #
    # Treated as read-only + Pro-gated, like the arbitrage scanner: the
    # report reveals the whole CFTC universe's positioning, which is a
    # map of where large money sits across ~470 contracts. Free tier gets
    # the contract list and nothing more.

    def _cot_guard(self, conn, h, need_data=True):
        """Returns (user_row, None) or (None, already-answered)."""
        user, _s = self._require_user(conn, h)
        if user is None:
            return None, True
        ud = _row_to_dict(user)
        try:
            from core.tiers import tier_at_least
            if not tier_at_least(ud.get("tier", "Free"), "Pro"):
                return None, _err(
                    h, "COT positioning data requires the Pro tier", 403)
        except ImportError:
            return None, _err(h, "tier entitlements unavailable", 503)
        if need_data:
            try:
                from data import cotstore as _cs
                if not _cs.table_summary(conn):
                    return None, _err(
                        h, "no COT data stored yet -- run "
                           "`python3 scripts/ingest_cot.py weekly`", 503)
            except Exception:
                return None, _err(h, "COT store unavailable", 503)
        return ud, None

    def _cot_markets(self, conn, h, qs):
        ud, done = self._cot_guard(conn, h, need_data=False)
        if done:
            return True
        try:
            from data import cotstore as _cs
            report = str((qs.get("report", ["disagg_comb"])[0] or
                          "disagg_comb")).strip()
            q = (qs.get("q", [""])[0] or "").strip()
            if q:
                rows = _cs.search_markets(conn, q, report)
            else:
                try:
                    limit = max(1, min(500, int(qs.get("limit", ["200"])[0])))
                except (TypeError, ValueError):
                    limit = 200
                rows = _cs.list_markets(conn, report, limit=limit)
            return _send_json(h, {
                "report": report,
                "query": q,
                "count": len(rows),
                "markets": rows,
                "newest": _cs.latest_report_date(conn, report),
                "stored": _cs.table_summary(conn),
            })
        except Exception as e:
            return _err(h, "cot markets failed: {}".format(e), 500)

    def _cot_contract(self, conn, h, qs):
        ud, done = self._cot_guard(conn, h)
        if done:
            return True
        code = str((qs.get("contract", [""])[0] or "")).strip()
        if not code:
            return _err(h, "contract required")
        report = str((qs.get("report", ["disagg_comb"])[0] or
                      "disagg_comb")).strip()
        try:
            weeks = int(qs.get("weeks", ["156"])[0])
        except (TypeError, ValueError):
            weeks = 156
        try:
            from data import cotstore as _cs
            out = _cs.analyse_contract(conn, code, report=report, weeks=weeks)
            if not out.get("market"):
                return _err(h, "unknown contract {}".format(code), 404)
            return _send_json(h, out)
        except Exception as e:
            return _err(h, "cot contract failed: {}".format(e), 500)

    def _cot_history(self, conn, h, qs):
        ud, done = self._cot_guard(conn, h)
        if done:
            return True
        code = str((qs.get("contract", [""])[0] or "")).strip()
        if not code:
            return _err(h, "contract required")
        report = str((qs.get("report", ["disagg_comb"])[0] or
                      "disagg_comb")).strip()
        category = (qs.get("category", [""])[0] or "").strip() or None
        try:
            limit = max(1, min(1000, int(qs.get("limit", ["260"])[0])))
        except (TypeError, ValueError):
            limit = 260
        try:
            from data import cotstore as _cs
            series = _cs.contract_history(conn, code, report=report,
                                          category=category, limit=limit)
            return _send_json(h, {
                "contract_code": code, "report": report,
                "category": category, "points": len(series), "series": series,
            })
        except Exception as e:
            return _err(h, "cot history failed: {}".format(e), 500)

    def _cot_sync(self, conn, h):
        """Pull the current-week files.

        CSRF-gated and Pro-gated, and rate-limited by the fact that it is
        a synchronous network call to a government site: one report set at
        a time, and the CFTC is asked once per report per call. There is
        no "refresh everything, repeatedly" affordance here on purpose --
        the release is weekly, so hammering it buys nothing and is rude.
        """
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        ud, done = self._cot_guard(conn, h, need_data=False)
        if done:
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from data import cot as _c
            from data import cotstore as _cs
        except ImportError:
            return _err(h, "cot modules unavailable", 503)
        report = str(data.get("report", "") or "").strip()
        if report not in _c.REPORTS:
            return _err(h, "report must be one of: {}".format(
                ", ".join(sorted(_c.REPORTS))))
        cache = os.environ.get("COT_CACHE_DIR") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "data", "cotcache")
        res = _cs.ingest_weekly(conn, report, cache_dir=cache, max_age=0)
        _audit(conn, ud["id"], "cot.sync", ud.get("tier", ""), "paper",
               {"report": report, "written": res["written"]})
        if not res["ok"]:
            return _err(h, "CFTC sync failed: {}".format(
                res["error"] or "no rows parsed"), 502)
        return _send_json(h, {"report": report, "rows": res["written"],
                              "report_date": res["report_date"],
                              "synced_at": int(time.time())})

    def _bt_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        strat = data.get("strategy_id", data.get("strategy", ""))
        symbol = str(data.get("symbol", "")).strip().upper()
        params = data.get("params", {})
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except Exception:
                params = {}
        from_ts = int(data.get("from_ts", data.get("from", 0)) or 0)
        to_ts = int(data.get("to_ts", data.get("to", 0)) or 0)
        if not symbol:
            return _err(h, "symbol required")
        # resolve strategy
        sid = None
        sname = ""
        try:
            if isinstance(strat, int) or (isinstance(strat, str) and str(strat).isdigit()):
                r = conn.execute("SELECT * FROM strategies WHERE id = ?", (int(strat),)).fetchone()
                if r is not None:
                    d = _row_to_dict(r)
                    sid, sname = d.get("id"), d.get("name", "")
            elif strat:
                r = conn.execute("SELECT * FROM strategies WHERE name = ?", (str(strat),)).fetchone()
                if r is not None:
                    d = _row_to_dict(r)
                    sid, sname = d.get("id"), d.get("name", "")
        except Exception:
            pass
        if not sname:
            sname = str(strat or "ema_trend")
        ud = _row_to_dict(user)
        try:
            from core.tiers import require_strategy
            require_strategy(ud.get("tier", "Free"), sname)
        except PermissionError as e:
            return _err(h, str(e), 403)
        except Exception:
            pass
        metrics, equity = _engine_backtest(conn, sname, symbol, params or {}, from_ts, to_ts)
        # Stride the equity curve rather than truncating it. A six-month run
        # produces ~259k points; equity[:5000] kept the first 11 days and
        # dropped the rest without saying so, so the chart rendered a
        # three-week curve under a six-month heading.
        downsampled = False
        try:
            from engines.backtest import downsample_equity
            equity, downsampled = downsample_equity(equity)
        except Exception:
            equity = list(equity or [])[:5000]
        cur = conn.execute(
            "INSERT INTO backtests (user_id, strategy_id, symbol, params_json, from_ts, to_ts,"
            " metrics_json, equity_json, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'done')",
            (ud["id"], sid, symbol, json.dumps(params or {}), from_ts, to_ts,
             json.dumps(metrics), json.dumps(equity)))
        conn.commit()
        bid = cur.lastrowid
        _audit(conn, ud["id"], "backtest.create", ud.get("tier", ""), "paper",
               {"id": bid, "strategy": sname, "symbol": symbol})
        return _send_json(h, {"id": bid, "metrics": metrics,
                              "equity": equity,
                              "equity_downsampled": downsampled}, status=201)

    def _bt_validate(self, conn, h):
        """Walk-forward validation for a strategy + parameter grid.

        Answers "if I had picked these parameters without seeing this
        data, what would they have scored?" rather than "what did this
        one parameter set score?", which is the number a plain backtest
        reports and the number that does not survive contact with a
        live tape.
        """
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        symbol = str(data.get("symbol", "")).strip().upper()
        strat = str(data.get("strategy", data.get("strategy_id", ""))).strip()
        if not symbol or not strat:
            return _err(h, "strategy and symbol required")
        grid = data.get("grid")
        if grid is not None and not isinstance(grid, dict):
            return _err(h, "grid must be an object of {param: [values]}")
        try:
            folds = max(1, min(8, int(data.get("folds", 3))))
        except (TypeError, ValueError):
            folds = 3
        objective_key = str(data.get("objective", "sharpe")).strip() or "sharpe"
        if objective_key not in ("sharpe", "profit_factor", "net_pnl"):
            return _err(h, "objective must be sharpe|profit_factor|net_pnl")
        try:
            limit = int(data.get("limit", 8000))
        except (TypeError, ValueError):
            limit = 8000
        limit = max(200, min(limit, 20000))
        # A sane default grid when the caller does not supply one, so the
        # button does something useful on first press.
        if not grid:
            grid = {"fast": [5, 9, 13], "slow": [21, 34, 55]} \
                if strat in ("ema_trend", "dual_ema") else None
            if grid is None:
                grid = {"period": [10, 20, 40], "entry_z": [1.5, 2.0, 2.5]}
        try:
            rows = conn.execute(
                "SELECT * FROM candles_1m WHERE symbol = ? ORDER BY ts ASC LIMIT ?",
                (symbol, limit)).fetchall()
        except Exception as e:
            return _err(h, "candles failed: {}".format(e), 500)
        candles = [_row_to_dict(r) for r in rows]
        if len(candles) < 60:
            return _send_json(h, {
                "symbol": symbol, "strategy": strat, "candles": len(candles),
                "skipped": "need at least 60 candles; have {}".format(len(candles)),
                "verdict": "not enough data to validate", "folds": [],
                "combos": 0, "is": {}, "oos": {}, "degradation": None,
                "robustness": 0.0})
        try:
            from engines.walkforward import walk_forward
            res = walk_forward(candles, strat, grid=grid, folds=folds,
                               objective_key=objective_key)
        except Exception as e:
            return _err(h, "validation failed: {}".format(e), 500)
        res["symbol"] = symbol
        ud = _row_to_dict(user)
        _audit(conn, ud["id"], "backtest.validate", ud.get("tier", ""), "paper",
               {"symbol": symbol, "strategy": strat, "folds": len(res.get("folds", [])),
                "degradation": res.get("degradation")})
        return _send_json(h, res)

    def _bt_list(self, conn, h, qs):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        try:
            limit = int((qs.get("limit", ["50"])[0]))
        except (TypeError, ValueError):
            limit = 50
        limit = max(1, min(limit, 200))
        if str(ud.get("tier", "")).lower() == "admin":
            rows = conn.execute("SELECT * FROM backtests ORDER BY id DESC LIMIT ?",
                                (limit,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM backtests WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                                (ud["id"], limit)).fetchall()
        items = []
        superseded = 0
        for r in rows:
            d = _row_to_dict(r)
            for k in ("params_json", "metrics_json", "equity_json"):
                try:
                    d[k.replace("_json", "")] = json.loads(d.get(k, "{}") if k != "equity_json" else d.get(k, "[]"))
                except Exception:
                    pass
            # Provenance, and it is recoverable from the row rather than from
            # memory: a run with no `engine` block predates the fill stamp,
            # so it was computed filling on the deciding bar's close. That
            # is a different number from the current convention and about
            # 40% more trades, so quoting it as comparable would be wrong.
            # The rows are left exactly as recorded; rewriting them would
            # destroy the only evidence of what was actually run.
            eng = (d.get("metrics") or {}).get("engine")
            if isinstance(eng, dict):
                d["engine"] = eng
            else:
                superseded += 1
                d["engine"] = None
                d["superseded"] = (
                    "computed before the fill stamp: this run filled on the "
                    "deciding bar's close, which is not comparable with "
                    "current results. Re-run to refresh.")
            items.append(d)
        out = {"backtests": items}
        if superseded:
            out["superseded"] = superseded
            out["superseded_note"] = (
                "%d of these %d runs predate the fill-convention stamp and "
                "were computed with a same-bar fill. Their metrics are "
                "retained as recorded." % (superseded, len(items)))
        return _send_json(h, out)

    def _bt_get(self, conn, h, path):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        bid = path.rsplit("/", 1)[-1]
        try:
            bid_i = int(bid)
        except (TypeError, ValueError):
            return _err(h, "invalid id")
        r = conn.execute("SELECT * FROM backtests WHERE id = ?", (bid_i,)).fetchone()
        if r is None:
            return _err(h, "not found", 404)
        d = _row_to_dict(r)
        if int(d.get("user_id")) != int(ud["id"]) and str(ud.get("tier", "")).lower() != "admin":
            return _err(h, "forbidden", 403)
        for k, default in (("params_json", "{}"), ("metrics_json", "{}"), ("equity_json", "[]")):
            try:
                d[k.replace("_json", "")] = json.loads(d.get(k, default))
            except Exception:
                pass
        return _send_json(h, d)

    # -- orders ----------------------------------------------------------
    def _order_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        # Normalise the symbol. Without this a client sending "xauusd"
        # created a *separate* position row from "XAUUSD" -- two rows for
        # one instrument, neither netting against the other, and the
        # lowercase one matched no quote so it was eventually filled at
        # the fallback price. One instrument, one spelling.
        symbol = str(data.get("symbol", "")).strip().upper()
        side = str(data.get("side", "")).strip().lower()
        otype = str(data.get("type", data.get("otype", data.get("order_type", "market")))).strip().lower() or "market"
        mode = str(data.get("mode", "paper")).strip().lower() or "paper"
        try:
            qty = float(data.get("qty", 0))
        except (TypeError, ValueError):
            return _err(h, "qty must be numeric")
        price = data.get("price", data.get("limit_price"))
        try:
            price_f = float(price) if price is not None else None
        except (TypeError, ValueError):
            price_f = None
        if not symbol:
            return _err(h, "symbol required")
        if side not in ("buy", "sell"):
            return _err(h, "side must be buy|sell")
        if qty <= 0:
            return _err(h, "qty must be > 0")
        if otype not in ("market", "limit", "stop", "trailing", "bracket"):
            otype = "market"
        if otype == "limit" and not price_f:
            return _err(h, "limit orders require price")
        ud = _row_to_dict(user)
        order = {"symbol": symbol, "side": side, "qty": qty, "type": otype,
                 "price": price_f, "mode": mode}
        # live gating
        if mode == "live":
            live_ok = os.environ.get("LIVE_TRADING_ENABLED", "0") == "1"
            if not live_ok:
                _risk_event(conn, ud["id"], "live_blocked", "LIVE_TRADING_ENABLED != 1", order)
                return _err(h, "live trading disabled", 403)
            try:
                from core.tiers import require_live
                require_live(ud.get("tier", "Free"))
            except PermissionError as e:
                _risk_event(conn, ud["id"], "live_blocked", str(e), order)
                return _err(h, str(e), 403)
            except ImportError as e:
                # Fail closed. A bare `except Exception: pass` here let a
                # broken/absent tier module wave every tier through the
                # live gate -- the one path where that is unacceptable.
                _risk_event(conn, ud["id"], "live_blocked",
                            "tier entitlements unavailable: %s" % e, order)
                return _err(h, "live trading unavailable: tier check failed", 503)
            if not data.get("confirm"):
                return _err(h, "live orders require {confirm: true}", 403)
        # risk check (paper + live)
        allow, reason = _engine_risk_check(conn, ud["id"], order)
        if not allow:
            _risk_event(conn, ud["id"], "reject", reason, order)
            _audit(conn, ud["id"], "order.rejected", ud.get("tier", ""), mode,
                   {"order": order, "reason": reason})
            return _err(h, "risk reject: {}".format(reason), 403)
        import secrets as _s
        coid = str(data.get("client_order_id", "") or _s.token_hex(8))
        cur = conn.execute(
            "INSERT INTO orders (user_id, symbol, side, type, qty, price, stop_price, status,"
            " mode, client_order_id) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (ud["id"], symbol, side, otype, qty, price_f, data.get("stop_price"), mode, coid))
        oid = cur.lastrowid
        conn.commit()
        fill = None
        if mode == "paper":
            try:
                fill = _apply_paper_fill(conn, ud["id"], oid, order)
            except Exception as e:
                conn.execute("UPDATE orders SET status = 'rejected' WHERE id = ?", (oid,))
                conn.commit()
                _risk_event(conn, ud["id"], "fill_error", str(e), order)
                return _err(h, "fill failed: {}".format(e), 500)
        else:
            # Live: submit to a real venue and believe only what it says.
            #
            # This used to run `_apply_paper_fill` whenever the router
            # returned something that was not "rejected" -- and the
            # router was a stub that returned "routed_stub". So a live
            # buy produced a simulated position, a fee and P&L for an
            # asset that was never bought. Now:
            #
            #   * the venue's own status decides the order's fate;
            #   * only a venue-confirmed fill writes to the local ledger;
            #   * an unreachable venue leaves the order `unknown`, which
            #     is the truth after a timeout, rather than `filled`.
            try:
                from data.feeds import place_live_order
                routed = place_live_order(
                    symbol, side, qty, otype, price_f,
                    broker=(str(data.get("broker")).strip() if data.get("broker") else None),
                    user_id=ud["id"], tier=ud.get("tier", "Free"),
                    client_order_id=coid)
            except Exception as e:
                # The order may or may not have reached the venue. Record
                # that honestly and make it findable, instead of
                # guessing.
                conn.execute(
                    "UPDATE orders SET status = 'unknown' WHERE id = ?", (oid,))
                conn.commit()
                _risk_event(conn, ud["id"], "live_unknown", str(e), order)
                _audit(conn, ud["id"], "order.unknown", ud.get("tier", ""), mode,
                       {"id": oid, "order": order, "error": str(e)})
                return _err(h, "live order state unknown — check the venue "
                                "before retrying: {}".format(e), 502)

            vstatus = str(routed.get("status") or "unknown")
            conn.execute(
                "UPDATE orders SET status = ?, venue_order_id = ? WHERE id = ?",
                (vstatus, str(routed.get("venue_order_id") or ""), oid))
            conn.commit()
            fill = routed
            if routed.get("filled"):
                # Only now does the local ledger learn about the fill.
                _apply_paper_fill(conn, ud["id"], oid, order)
            else:
                _audit(conn, ud["id"], "order.not_filled", ud.get("tier", ""),
                       mode, {"id": oid, "order": order, "venue": routed})
        _audit(conn, ud["id"], "order.create", ud.get("tier", ""), mode,
               {"id": oid, "order": order, "fill": fill})
        o = conn.execute("SELECT * FROM orders WHERE id = ?", (oid,)).fetchone()
        od = _row_to_dict(o)
        # The order fields are echoed at the top level as well as under
        # "order". A client reading r.id / r.status got undefined and
        # rendered "order #?" for a trade that had in fact gone through.
        resp = {"order": od, "fill": fill}
        for k in ("id", "symbol", "side", "type", "qty", "price", "status", "mode"):
            if k in od:
                resp[k] = od[k]
        return _send_json(h, resp, status=201)

    def _order_list(self, conn, h, qs):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        try:
            limit = int(qs.get("limit", ["50"])[0])
        except (TypeError, ValueError):
            limit = 50
        limit = max(1, min(limit, 200))
        rows = conn.execute("SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                            (ud["id"], limit)).fetchall()
        return _send_json(h, {"orders": [_row_to_dict(r) for r in rows]})

    def _order_cancel(self, conn, h, path):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        oid = path.rsplit("/", 1)[-1]
        try:
            oid_i = int(oid)
        except (TypeError, ValueError):
            return _err(h, "invalid id")
        ud = _row_to_dict(user)
        r = conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?",
                         (oid_i, ud["id"])).fetchone()
        if r is None:
            return _err(h, "not found", 404)
        d = _row_to_dict(r)
        # 'unknown' is cancellable precisely because it may have reached
        # the exchange and still be working. Excluding it -- as this did --
        # left an operator unable to stop the one order most likely to
        # need stopping.
        if d.get("status") not in ("open", "routed", "unknown", "new", "partial"):
            return _err(h, "only open orders can be cancelled (status={})".format(d.get("status")))
        mode = d.get("mode", "paper")
        # A live cancel has to reach the venue. Flipping the local row to
        # 'cancelled' while the exchange keeps the order working is a lie
        # that only surfaces later as an unexpected fill.
        if mode == "live":
            try:
                from data.feeds import cancel_live_order
                cancel_live_order(d, user=ud)
            except Exception as e:
                # Leave the row alone. Marking it cancelled when the venue
                # refused is the exact failure this avoids.
                _audit(conn, ud["id"], "order.cancel_failed", ud.get("tier", ""),
                       mode, {"id": oid_i, "error": str(e)})
                return _err(h, "venue cancel failed -- order left as {}: {}"
                            .format(d.get("status"), e), 502)
        conn.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (oid_i,))
        conn.commit()
        _audit(conn, ud["id"], "order.cancel", ud.get("tier", ""), d.get("mode", "paper"),
               {"id": oid_i})
        o = conn.execute("SELECT * FROM orders WHERE id = ?", (oid_i,)).fetchone()
        return _send_json(h, {"order": _row_to_dict(o)})

    def _flatten(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        ud = _row_to_dict(user)
        data, _e = _read_json(h)
        mode = str((data or {}).get("mode", "paper")).lower() or "paper"
        rows = conn.execute("SELECT * FROM positions WHERE user_id = ? AND qty != 0",
                            (ud["id"],)).fetchall()
        closed = []
        rejected = []
        for r in rows:
            pd = _row_to_dict(r)
            sym = pd.get("symbol", "")
            qty = float(pd.get("qty") or 0)
            if qty == 0:
                continue
            side = "sell" if qty > 0 else "buy"
            order = {"symbol": sym, "side": side, "qty": abs(qty), "type": "market",
                     "price": None, "mode": mode}
            allow, reason = _engine_risk_check(conn, ud["id"], order)
            if not allow:
                _risk_event(conn, ud["id"], "flatten_reject", reason, order)
                # Report it. A silent skip made a partial flatten
                # indistinguishable from "you held nothing", so the
                # operator believed they were flat while still exposed.
                rejected.append({"symbol": sym, "qty": abs(qty),
                                 "stage": "risk", "reason": reason})
                continue
            import secrets as _s
            cur = conn.execute(
                "INSERT INTO orders (user_id, symbol, side, type, qty, status, mode,"
                " client_order_id) VALUES (?, ?, ?, 'market', ?, 'open', ?, ?)",
                (ud["id"], sym, side, abs(qty), mode, _s.token_hex(8)))
            oid = cur.lastrowid
            conn.commit()
            try:
                fill = _apply_paper_fill(conn, ud["id"], oid, order)
            except Exception as e:
                conn.execute("UPDATE orders SET status = 'rejected' WHERE id = ?", (oid,))
                conn.commit()
                _risk_event(conn, ud["id"], "flatten_error", str(e), order)
                rejected.append({"symbol": sym, "qty": abs(qty),
                                 "stage": "fill", "reason": str(e)})
                continue
            closed.append({"order_id": oid, "symbol": sym, "qty": abs(qty), "fill": fill})
        _audit(conn, ud["id"], "positions.flatten", ud.get("tier", ""), mode,
               {"closed": len(closed), "rejected": len(rejected)})
        payload = {"closed": closed, "count": len(closed),
                   "rejected": rejected, "rejected_count": len(rejected)}
        # Partial success is a 409, not a 200: the caller asked to close
        # everything and something is still open.
        if rejected and not closed:
            return _send_json(h, payload, status=409)
        return _send_json(h, payload)

    def _portfolio(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        # Two different sets, deliberately:
        #   * every row carries the per-symbol realized P&L ledger, and
        #     that must be summed over ALL rows including the closed
        #     qty=0 ones. Filtering first reported realized_pnl = 0 for
        #     an account that had actually realised a large loss.
        #   * only non-zero rows are open positions, and only those are
        #     listed as holdings.
        all_rows = conn.execute(
            "SELECT * FROM positions WHERE user_id = ?", (ud["id"],)).fetchall()
        total_real = 0.0
        for r in all_rows:
            total_real += float(_row_to_dict(r).get("realized_pnl") or 0)
        poss = [r for r in all_rows if float(_row_to_dict(r).get("qty") or 0) != 0]
        fills = conn.execute("SELECT * FROM fills WHERE user_id = ? ORDER BY id DESC LIMIT 50",
                             (ud["id"],)).fetchall()
        out_pos = []
        total_unreal = 0.0
        for r in poss:
            pd = _row_to_dict(r)
            last = _latest_price(conn, pd.get("symbol", ""), pd.get("avg_price") or 0)
            qty = float(pd.get("qty") or 0)
            avg = float(pd.get("avg_price") or 0)
            unreal = (last - avg) * qty
            total_unreal += unreal
            pd["last"] = last
            pd["unrealized_pnl"] = round(unreal, 2)
            out_pos.append(pd)
        # Surface the live trading status so the UI can reflect it. A
        # user whose tier and env both allow live should see that, even
        # while the default broker is still paper.
        live_enabled = False
        try:
            from brokers import live_trading_enabled
            tier_live = self._tier_live_enabled(conn, ud)
            live_enabled = live_trading_enabled() and tier_live
        except Exception:
            live_enabled = False
        # Cash balance from the accounts table. The paper broker reads
        # the same row, so this is the single source of truth for the
        # displayed balance.
        cash = 0.0
        starting = 0.0
        try:
            acct = conn.execute(
                "SELECT cash, starting_cash FROM accounts WHERE user_id = ?",
                (ud["id"],)).fetchone()
            if acct is not None:
                cash = float(acct["cash"] or 0.0)
                starting = float(acct["starting_cash"] or 0.0)
        except Exception:
            cash = 0.0
            starting = 0.0
        # Paper availability: the Python node trades paper unless the
        # operator forced live-only (MAFUTANI_LIVE_ONLY=1). The hosted
        # port is live-only; both surfaces must agree on what the
        # buttons can do.
        paper_enabled = os.environ.get("MAFUTANI_LIVE_ONLY",
                                       "0") != "1"
        return_pct = None
        base = starting or (starting + sum(
            float(_row_to_dict(r).get("realized_pnl") or 0)
            for r in all_rows))
        if base > 0:
            return_pct = round((total_unreal + total_real) / base * 100.0, 4)
        return _send_json(h, {"positions": out_pos,
                              "fills": [_row_to_dict(f) for f in fills],
                              "cash": round(cash, 2),
                              "starting_cash": round(starting, 2),
                              "paper_enabled": paper_enabled,
                              "live_trading_enabled": live_enabled,
                              "live_venue": None,
                              "live_reason": (
                                  "live execution is not configured on "
                                  "this node (paper venue)"),
                              "tier": ud.get("tier", ""),
                              "default_broker": "paper",
                              "commcoin": self._commcoin_block(ud),
                              "summary": {"unrealized_pnl": round(total_unreal, 2),
                                          "realized_pnl": round(total_real, 2),
                                          "total_pnl": round(total_unreal + total_real, 2),
                                          "starting_cash": round(starting, 2),
                                          "return_pct": return_pct}})

    def _commcoin_block(self, ud):
        """The portfolio's CommCoin wallet summary, mirroring the hosted
        TS implementation: available + balance + reference/market price +
        an honest reason when the chain is unreachable. Every node serves
        its own chain, so this works on the edge exactly as it does on
        the hosted backend."""
        mft = {"available": False, "balance_mft": None,
               "reference_value_usd": None, "market_price_usd": None,
               "value_usd": None, "note": "", "coin_symbol": "MFT",
               "reason": ""}
        try:
            c = self._mft_chain()
            try:
                info = c.chain_info() or {}
                balance = None
                path = self._mft_wallet_path(ud.get("id"))
                if os.path.isfile(path):
                    try:
                        from chain.wallet import Wallet
                        winfo = Wallet(path).load().info(c) or {}
                        try:
                            balance = float(winfo.get("balance_mft") or 0)
                        except (TypeError, ValueError):
                            balance = None
                    except Exception:
                        balance = None
                price = 0.0
                try:
                    price = float(os.environ.get("MAFUTANI_MFT_USD_PRICE")
                                  or "0")
                except (TypeError, ValueError):
                    price = 0.0
                ref = info.get("reference_value_usd")
                try:
                    ref = float(ref) if ref is not None else None
                except (TypeError, ValueError):
                    ref = None
                mft["available"] = True
                mft["balance_mft"] = (balance if balance is not None
                                      else 0.0)
                mft["reference_value_usd"] = ref
                mft["market_price_usd"] = price if price > 0 else None
                mft["value_usd"] = (round(balance * price, 2)
                                    if (price > 0 and balance is not None)
                                    else None)
                mft["note"] = (
                    "operator-set MFT/USD price; not a market guarantee"
                    if price > 0 else
                    "no MFT/USD market price configured; reference "
                    "metadata is not included in equity")
                mft["coin_symbol"] = info.get("coin_symbol") or "MFT"
            finally:
                c.close()
        except Exception as e:
            mft["reason"] = "CommCoin service unreachable: {}".format(e)
        return mft

    # -- risk ------------------------------------------------------------
    def _risk_get(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        try:
            from core.risk import get_limits
            lim = get_limits(conn, ud["id"])
        except Exception:
            lim = {}
        return _send_json(h, lim)

    def _risk_set(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        ud = _row_to_dict(user)
        try:
            from core.risk import set_limits
            lim = set_limits(conn, ud["id"], data or {})
        except Exception as e:
            return _err(h, "risk update failed: {}".format(e), 500)
        _audit(conn, ud["id"], "risk.update", ud.get("tier", ""), "paper",
               {"patch": data or {}})
        return _send_json(h, lim)

    # -- journal ----------------------------------------------------------
    # -- agents -----------------------------------------------------------
    def _agent_market(self, conn, symbols, bars=250):
        """Market snapshot the agents read: candles + latest quote per symbol.

        Symbols are normalised, and a symbol with no stored tape is
        reported rather than silently skipped -- otherwise an operator
        cannot tell an idle agent apart from one watching an instrument
        that does not exist.
        """
        market = {}
        missing = []
        for sym in symbols:
            s = str(sym or "").strip().upper()
            if not s:
                continue
            try:
                rows = conn.execute(
                    "SELECT * FROM candles_1m WHERE symbol = ?"
                    " ORDER BY ts DESC LIMIT ?", (s, int(bars))).fetchall()
            except Exception:
                rows = []
            if not rows:
                missing.append(s)
                continue
            quote = None
            try:
                q = conn.execute(
                    "SELECT * FROM quotes_l1 WHERE symbol = ?"
                    " ORDER BY ts DESC LIMIT 1", (s,)).fetchone()
                if q is not None:
                    quote = _row_to_dict(q)
            except Exception:
                quote = None
            market[s] = {"candles": [_row_to_dict(r) for r in rows][::-1],
                         "quote": quote or {}}
        return market, missing

    def _agents_list(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        try:
            from brokers.agent import runtime
        except Exception as e:
            return _err(h, "agent runtime unavailable: {}".format(e), 503)
        return _send_json(h, runtime().snapshot())

    def _agent_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        try:
            from brokers.agent import Mandate, MandateError, runtime
            m = Mandate(
                name=str(data.get("name", "")).strip() or "agent",
                strategy=str(data.get("strategy", "ema_trend")).strip(),
                symbols=data.get("symbols") or [],
                max_notional=data.get("max_notional", 50000),
                max_actions_per_hour=data.get("max_actions_per_hour", 12),
                # auto_execute is opt-in and defaults off.
                auto_execute=bool(data.get("auto_execute", False)),
                mode=str(data.get("mode", "paper")).strip().lower(),
                params=data.get("params") or {},
                agent_id=data.get("agent_id"))
        except Exception as e:
            # MandateError carries the operator-facing reason.
            return _err(h, "mandate invalid: {}".format(e), 400)
        if not m.symbols:
            return _err(h, "a mandate with no symbols has no authority", 400)
        ud = _row_to_dict(user)
        if m.mode == "live":
            # A live mandate is refused unless the operator says so
            # explicitly *and* the host and tier both permit it.
            if not data.get("confirm_live"):
                return _err(h, "live mandates require {confirm_live: true}", 403)
            allowed, reason = _live_allowed(ud)
            if not allowed:
                return _err(h, reason, 403)
        try:
            rt = runtime()
            agent = rt.add(m)
        except Exception as e:
            return _err(h, str(e), 409)
        # An executor is attached only when the mandate may act. Without
        # one the agent still proposes, and the runtime fails closed
        # rather than pretending an order went out.
        if m.auto_execute:
            agent.executor = _make_agent_executor(conn, ud, m.mode)
        if data.get("start"):
            rt.start(m.agent_id)
        _audit(conn, ud["id"], "agent.create", ud.get("tier", ""), m.mode,
               m.to_dict())
        return _send_json(h, {"agent": m.to_dict(),
                              "auto_execute": m.auto_execute}, status=201)

    def _agent_tick(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err is not None and data is None:
            data = {}
        data = data or {}
        try:
            from brokers.agent import runtime
        except Exception as e:
            return _err(h, "agent runtime unavailable: {}".format(e), 503)
        rt = runtime()
        if not rt.agents:
            return _send_json(h, {"proposals": [], "count": 0, "agents": [],
                                  "note": "no agents registered"})
        try:
            bars = max(80, min(1000, int(data.get("bars", 250))))
        except (TypeError, ValueError):
            bars = 250
        syms = set()
        for a in rt.agents.values():
            syms.update(a.mandate.symbols)
        market, missing = self._agent_market(conn, sorted(syms), bars)
        rt.set_market(market)
        proposals = rt.tick()
        return _send_json(h, {
            "proposals": [p.to_dict() for p in proposals],
            "count": len(proposals),
            "scanned_symbols": sorted(market.keys()),
            "missing_symbols": missing,
            "agents": rt.snapshot()["agents"],
        })

    def _agent_action(self, conn, h, path):
        """start | pause | retire | ratify | auto on an agent id."""
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err is not None and data is None:
            data = {}
        data = data or {}
        tail = path[len("/api/agents/"):].strip("/")
        parts = tail.split("/")
        agent_id = parts[0] if parts else ""
        action = parts[1] if len(parts) > 1 else ""
        try:
            from brokers.agent import runtime
        except Exception as e:
            return _err(h, "agent runtime unavailable: {}".format(e), 503)
        rt = runtime()
        agent = rt.get(agent_id)
        if agent is None:
            return _err(h, "no such agent", 404)
        ud = _row_to_dict(user)
        if action == "start":
            rt.start(agent_id)
        elif action == "pause":
            rt.pause(agent_id)
        elif action == "retire":
            rt.remove(agent_id)
        elif action == "auto":
            ok, reason = self._agent_arm(agent, data, ud, conn)
            if not ok:
                return _err(h, reason, 403)
        elif action == "ratify":
            return self._agent_ratify(conn, h, agent, data)
        else:
            return _err(h, "unknown agent action", 400)
        _audit(conn, ud["id"], "agent." + (action or "?"), ud.get("tier", ""),
               agent.mandate.mode if action != "retire" else "paper",
               {"agent": agent_id})
        return _send_json(h, {
            "ok": True,
            "agent": agent.status() if agent_id in rt.agents else {"retired": True}})

    def _agent_arm(self, agent, data, ud, conn=None):
        """Arm or disarm auto-execution.

        This is the most consequential thing an operator can do here, so
        it carries its own explicit confirm flag and re-checks the host
        and tier from scratch rather than trusting the stored mandate.
        """
        want = bool(data.get("enabled"))
        if not want:
            agent.executor = None
            agent.mandate.auto_execute = False
            return True, ""
        if not data.get("confirm"):
            return False, "arming auto-execute requires {confirm: true}"
        if agent.mandate.mode == "live":
            allowed, reason = _live_allowed(ud)
            if not allowed:
                return False, reason
        if conn is None:
            # Cannot build an executor without a connection, so refuse
            # rather than set the flag and leave the agent unable to act.
            return False, "no connection to arm auto-execute"
        agent.executor = _make_agent_executor(conn, ud, agent.mandate.mode)
        agent.mandate.auto_execute = True
        return True, ""

    def _agent_ratify(self, conn, h, agent, data):
        """Human-in-the-loop: turn a held proposal into a real order.

        The proposal still passes the platform's own risk engine. An
        operator approving an agent's idea does not exempt it from the
        same checks a manual click goes through.
        """
        ud = _row_to_dict(user)
        ts = data.get("ts")
        prop = None
        for p in reversed(agent.proposals):
            if ts is None or p.ts == ts:
                prop = p
                break
        if prop is None:
            return _err(h, "no matching proposal", 404)
        if prop.outcome == "executed":
            return _err(h, "proposal already executed", 409)
        if not agent.mandate.may_trade(prop.symbol):
            return _err(h, "symbol outside mandate", 403)
        if not agent.mandate.rate_ok():
            return _err(h, "agent action budget exhausted for this hour", 429)
        _audit(conn, ud["id"], "agent.ratify", ud.get("tier", ""),
               agent.mandate.mode,
               {"agent": agent.mandate.agent_id, "symbol": prop.symbol,
                "side": prop.side, "qty": prop.qty})
        try:
            result = _dispatch_order(conn, ud, prop, agent.mandate.mode)
        except Exception as e:
            return _err(h, "order failed: {}".format(e), 400)
        if not result.get("ok"):
            return _err(h, result.get("error", "order rejected"), 400)
        prop.outcome = "executed"
        prop.order_id = result.get("id")
        prop.notes.append("ratified by operator")
        agent.mandate.record_action()
        agent.stats["executed"] = agent.stats.get("executed", 0) + 1
        return _send_json(h, {"ok": True, "proposal": prop.to_dict(),
                              "order_id": result.get("id")})

    def _journal_list(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        rows = conn.execute("SELECT * FROM journal WHERE user_id = ? ORDER BY id DESC LIMIT 100",
                            (ud["id"],)).fetchall()
        return _send_json(h, {"entries": [_row_to_dict(r) for r in rows]})

    def _journal_add(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        ud = _row_to_dict(user)
        try:
            ts = int(data.get("ts", int(time.time())) or int(time.time()))
        except (TypeError, ValueError):
            ts = int(time.time())
        cur = conn.execute(
            "INSERT INTO journal (user_id, ts, symbol, strategy, note, pnl_ref)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (ud["id"], ts, str(data.get("symbol", "")),
             str(data.get("strategy", "")), str(data.get("note", "")),
             data.get("pnl_ref")))
        conn.commit()
        r = conn.execute("SELECT * FROM journal WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _send_json(h, _row_to_dict(r), status=201)

    # -- admin --------------------------------------------------------------
    def _admin_overview(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        def _count(sql, args=()):
            try:
                r = conn.execute(sql, args).fetchone()
                return int(r[0])
            except Exception:
                return 0
        return _send_json(h, {
            "users": _count("SELECT COUNT(*) FROM users"),
            "sessions": _count("SELECT COUNT(*) FROM sessions"),
            "symbols": _count("SELECT COUNT(*) FROM symbols"),
            "candles": _candle_row_total(conn),
            "quotes": _count("SELECT COUNT(*) FROM quotes_l1"),
            "orders": _count("SELECT COUNT(*) FROM orders"),
            "fills": _count("SELECT COUNT(*) FROM fills"),
            "backtests": _count("SELECT COUNT(*) FROM backtests"),
            "risk_events": _count("SELECT COUNT(*) FROM risk_events"),
            "feed_health": _count("SELECT COUNT(*) FROM feed_health"),
            # How many books are down *right now*. The raw count above is
            # cumulative and only grows, so on a long-lived deployment it
            # stops saying anything about whether the feeds currently work --
            # which is the question an operator opens this page to answer.
            # "Latest row per (symbol, venue) is a down" is the transition
            # semantics from data/feeds.py expressed as a query.
            "feeds_down": _count(
                "SELECT COUNT(DISTINCT symbol || '|' || venue) FROM feed_health"
                " WHERE id IN (SELECT MAX(id) FROM feed_health"
                "               GROUP BY symbol, venue) AND kind = 'down'"),
            "audit": _count("SELECT COUNT(*) FROM audit_log"),
        })

    def _admin_audit(self, conn, h, qs):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        try:
            limit = int(qs.get("limit", ["100"])[0])
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 500))
        action = (qs.get("action", [""])[0] or "").strip()
        try:
            if action:
                rows = conn.execute("SELECT * FROM audit_log WHERE action = ?"
                                    " ORDER BY id DESC LIMIT ?", (action, limit)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
                                    (limit,)).fetchall()
            return _send_json(h, {"audit": [_row_to_dict(r) for r in rows]})
        except Exception as e:
            return _err(h, "audit failed: {}".format(e), 500)

    def _admin_users(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        try:
            rows = conn.execute(
                "SELECT id, email, tier, disabled, created_at FROM users ORDER BY id").fetchall()
            users = []
            for r in rows:
                d = _row_to_dict(r)
                users.append({
                    "id": d.get("id"), "email": d.get("email"),
                    "tier": d.get("tier"), "disabled": d.get("disabled"),
                    "created_at": d.get("created_at"),
                })
            return _send_json(h, {"users": users})
        except Exception as e:
            return _err(h, "users failed: {}".format(e), 500)

    def _admin_user_disable(self, conn, h, path):
        """POST /api/admin/users/<id>/disable  {"disabled": true|false}

        RFF-005 acceptance: "Admin can disable symbol/user."

        The read side already existed -- the session lookup filters on
        `disabled = 0` (see _session_user), so flipping this column logs the
        user out of every device on their next request without touching the
        sessions table. What was missing was any way to set it.
        """
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        try:
            target_id = int(path.split("/")[4])
        except (TypeError, ValueError, IndexError):
            return _err(h, "bad user id in path", 400)
        body, berr = _read_json(h)
        if berr:
            return _err(h, berr, 400)
        body = body or {}
        # Default to disabling when the flag is absent: an operator clicking
        # "disable" should not have to remember to also send the value, and
        # an explicit re-enable passes {"disabled": false}.
        want = bool(body.get("disabled", True))
        admin_id = _row_to_dict(user).get("id")
        if target_id == admin_id and want:
            # Self-disable would remove the last way back in: the session
            # filter rejects a disabled user, so the request that disabled
            # them is also the one that ends their access. Refuse rather than
            # let an admin lock the deployment out of its own admin page.
            return _err(h, "cannot disable your own account", 409)
        row = conn.execute("SELECT id, email, tier, disabled FROM users WHERE id = ?",
                           (target_id,)).fetchone()
        if row is None:
            return _err(h, "no such user: {}".format(target_id), 404)
        before = _row_to_dict(row)
        try:
            conn.execute("UPDATE users SET disabled = ? WHERE id = ?",
                         (1 if want else 0, target_id))
            conn.commit()
        except Exception as e:
            return _err(h, "disable failed: {}".format(e), 500)
        _audit(conn, admin_id, "admin.user.disable" if want else "admin.user.enable",
               tier=_row_to_dict(user).get("tier", ""),
               details={"user_id": target_id, "email": before.get("email"),
                        "was_disabled": before.get("disabled")})
        return _send_json(h, {"user_id": target_id,
                              "email": before.get("email"),
                              "disabled": 1 if want else 0})

    def _admin_symbol_disable(self, conn, h, path):
        """POST /api/admin/symbols/<symbol>/disable  {"enabled": true|false}

        Three read paths already honour `symbols.enabled` (screener,
        live quotes, symbol listing), so disabling hides a symbol from the
        UI and the pollers without dropping its history. Default is to
        disable, matching the user endpoint.
        """
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        raw = path[len("/api/admin/symbols/"):-len("/disable")]
        symbol = str(raw or "").strip().upper()
        if not symbol:
            return _err(h, "bad symbol in path", 400)
        body, berr = _read_json(h)
        if berr:
            return _err(h, berr, 400)
        body = body or {}
        want = bool(body.get("enabled", False))  # inverse flag: default off
        row = conn.execute("SELECT symbol, name, enabled FROM symbols WHERE symbol = ?",
                           (symbol,)).fetchone()
        if row is None:
            return _err(h, "no such symbol: {}".format(symbol), 404)
        before = _row_to_dict(row)
        try:
            conn.execute("UPDATE symbols SET enabled = ? WHERE symbol = ?",
                         (1 if want else 0, symbol))
            conn.commit()
        except Exception as e:
            return _err(h, "disable failed: {}".format(e), 500)
        _audit(conn, _row_to_dict(user).get("id"),
               "admin.symbol.enable" if want else "admin.symbol.disable",
               tier=_row_to_dict(user).get("tier", ""),
               details={"symbol": symbol, "name": before.get("name"),
                        "was_enabled": before.get("enabled")})
        return _send_json(h, {"symbol": symbol, "name": before.get("name"),
                              "enabled": 1 if want else 0})

    def _admin_audit_csv(self, conn, h, qs):
        """GET /api/admin/audit.csv -- RFF-005's "export audit CSV".

        Deliberately not the JSON endpoint with a different Accept header.
        An export is a different job from a page read: it is unbounded by
        the 500-row UI cap and it is filed, forwarded and opened in a
        spreadsheet, which is why the cells are formula-injection guarded.
        """
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        try:
            limit = int(qs.get("limit", ["10000"])[0])
        except (TypeError, ValueError):
            limit = 10000
        limit = max(1, min(limit, 100000))
        action = (qs.get("action", [""])[0] or "").strip()
        try:
            if action:
                rows = conn.execute(
                    "SELECT id, ts, actor_user_id, action, tier, paper_live,"
                    " details_json FROM audit_log WHERE action = ?"
                    " ORDER BY id DESC LIMIT ?", (action, limit)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, ts, actor_user_id, action, tier, paper_live,"
                    " details_json FROM audit_log ORDER BY id DESC LIMIT ?",
                    (limit,)).fetchall()
            out = []
            for r in rows:
                d = _row_to_dict(r)
                # Render the timestamp as ISO-8601 UTC rather than an epoch
                # integer: the epoch is correct but forces a conversion step
                # on whoever is actually reading the export.
                ts = d.get("ts")
                try:
                    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))
                except (TypeError, ValueError, OSError):
                    ts = ""
                d["ts"] = ts
                out.append(d)
            return _send_csv(
                h,
                ["id", "ts", "actor_user_id", "action", "tier", "paper_live",
                 "details_json"],
                out, filename="audit-export.csv")
        except Exception as e:
            return _err(h, "audit export failed: {}".format(e), 500)



    # -- policies / locale / MFT chain / Daraja ------------------------
    def _policies(self, h):
        doc = ""
        for p in ("docs/POLICIES.md", "POLICIES.md"):
            try:
                with open(os.path.join(ROOT, p), "r", encoding="utf-8") as f:
                    doc = f.read(); break
            except Exception:
                pass
        summary = {
            "experimental_unaudited": True,
            "not_hardened_or_certified_for_all_industries_or_disciplines": True,
            "not_financial_investment_legal_tax_or_title_advice": True,
            "paper_default_live_crypto_can_cause_real_loss": True,
            "commcoin_mft_irreversible_total_loss_possible": True,
            "no_guaranteed_security_consensus_value_liquidity_settlement_or_compliance": True,
            "coin_reference_usd_metadata_only_not_market_price_or_guarantee": True,
            "design_goals_not_guarantees": True,
            "pqc_stateful_never_reuse_indexes_or_restore_stale_backups": True,
            "mpesa_daraja_third_party_acceptance_not_settlement": True,
            "operator_owns_credentials_callbacks_reconciliation_compliance": True,
            "kyc_hooks_zero_dep_workflow_only_not_legal_compliance": True,
            "land_asset_records_not_legal_title_registry_or_proof_of_ownership": True,
            "cpip_external_refs_report_only_no_safe_auto_update_or_auto_apply": True,
            "no_replacement_for_audits_formal_threat_adversarial_testing_vetted_pqc_migration_operator_controls": True,
            "epoch_seed": "100000000000 MFT every 182 days (deterministic protocol rule; no economic guarantee)",
            "token_expiry_replacement": "deterministic per consensus; expired outputs not spendable",
        }
        caveats = [
            "Not hardened/certified for any industry or discipline (finance, land/title/registry, healthcare, government, safety-critical, regulated use).",
            "No guaranteed security, consensus correctness, value, liquidity, convertibility, settlement, or compliance. System is experimental/unaudited.",
            "CPIP/external references are report-only. No safe auto-update or auto-apply from CPIP; auto-apply is intentionally excluded. Manual security review required.",
            "No replacement for audits. Production reliance requires independent crypto/consensus/security audits, formal/threat modeling, adversarial/fuzz/fork-stall testing, vetted standardized PQC migration (e.g., SLH-DSA/ML-DSA or audited implementations) with versioned test vectors, and operator compliance/custody controls.",
            "Land/asset transaction metadata/hash anchors are NOT legal title, NOT a registry, and NOT proof of ownership/enforceability. 'Any size' is technically bounded (UTXOs, tx/block bounds, memo/record limits, wallet PQC signature capacity, token expiry). Current token expiry semantics may be unsuitable for durable land/title.",
        ]
        # Wiki articles resolve to this request's host, never a
        # hardcoded domain; the hosted TS port serves the same articles.
        site_url = ""
        try:
            host = (h.headers.get("Host") or "").split(":")[0].strip()
            if host:
                site_url = "https://" + host
        except Exception:
            site_url = ""
        try:
            from core.wiki import wiki_articles
            wiki = wiki_articles(site_url)
        except Exception:
            wiki = []
        return _send_json(h, {
            "ok": True,
            "summary": summary,
            "caveats": caveats,
            "document": doc,
            "wiki": wiki,
            "path": "docs/POLICIES.md",
        })

    def _i18n_info(self, h, qs):
        try:
            from core.i18n import locale_info, negotiate, SUPPORTED
        except Exception as e:
            return _err(h, "i18n unavailable: {}".format(e), 503)
        req = (qs.get("locale") or [""])[0]
        al = h.headers.get("Accept-Language", "")
        loc = negotiate(accept_language=al, requested=req)
        info = locale_info(loc)
        info["negotiated_from"] = {"requested": req or None, "accept_language": al or None}
        return _send_json(h, info)

    def _i18n_messages(self, h, qs):
        try:
            from core.i18n import catalog, negotiate
        except Exception as e:
            return _err(h, "i18n unavailable: {}".format(e), 503)
        req = (qs.get("locale") or [""])[0]
        al = h.headers.get("Accept-Language", "")
        loc = negotiate(accept_language=al, requested=req)
        return _send_json(h, {"locale": loc, "messages": catalog(loc)})

    def _mft_chain(self):
        from chain.ledger import Chain
        return Chain()

    def _mft_info(self, h):
        try:
            c = self._mft_chain()
            try:
                info = c.chain_info()
                tip = c.tip()
                info["disclaimer"] = "Experimental/unaudited chain software. Not financial, investment, legal, tax, or title advice. CommCoin/MFT keys and transactions may be irreversible; bugs/consensus/key loss can cause total loss."
                info["reference_value_is_metadata_only"] = True
                info["no_guarantees"] = "No guaranteed security, consensus correctness, value, liquidity, settlement, or compliance. Reference/config values and design goals do not guarantee fitness for any industry/discipline, including land/title/registry."
                info["cpip_policy"] = "CPIP/external refs are report-only; no safe auto-update/auto-apply (intentionally excluded)."
                info["land_records"] = "Memo/record fields can anchor bounded metadata/hashes only. NOT legal title, NOT a registry, NOT proof of ownership. Current token expiry/UTXO semantics may be unsuitable for durable land/title. Requires audits, legal/registry process, and operator controls."
                info["consensus"] = {
                    "epoch_seconds": 15724800,
                    "epoch_days": 182,
                    "epoch_reward_base": 100000000000 * 10**8,
                    "seed_per_epoch": "100000000000 " + str(info.get("coin_symbol","MFT")),
                    "token_lifetime_epochs": 1,
                    "expiry_model": "outputs expire after lifetime; unspendable when expired; replaced by epoch seeding",
                    "pow": "SHAKE256 adjustable, SBC-friendly",
                }
                return _send_json(h, info)
            finally:
                c.close()
        except Exception as e:
            return _err(h, "chain unavailable: {}".format(e), 503)

    def _mft_blocks(self, h, qs):
        try:
            c = self._mft_chain()
            try:
                try:
                    limit = max(1, min(50, int((qs.get("limit") or ["10"])[0])))
                except Exception:
                    limit = 10
                height = c.height()
                blocks = []
                for hh in range(height, max(-1, height - limit), -1):
                    b = c.get_block(hh)
                    if b:
                        blocks.append({"height": b["height"], "hash": b["hash"], "prev": b["prev"],
                                       "ts": b["ts"], "bits": b["bits"], "epoch": b["epoch"],
                                       "tx_count": len(json.loads(b.get("body") or "[]"))})
                return _send_json(h, {"height": height, "blocks": blocks})
            finally:
                c.close()
        except Exception as e:
            return _err(h, "chain unavailable: {}".format(e), 503)

    def _mft_balance(self, h, qs):
        addr = (qs.get("address") or [""])[0].strip()
        if not addr:
            return _err(h, "address required", 400)
        try:
            c = self._mft_chain()
            try:
                epoch = c.current_epoch()
                bal = c.balance(addr, current_epoch=epoch)
                utxos = c.utxos_for_address(addr, current_epoch=epoch, include_expired=True)
                return _send_json(h, {
                    "address": addr, "epoch": epoch,
                    "spendable_base": bal, "spendable_mft": str(bal // 10**8),
                    "utxos": [{"txid": u["txid"], "vout": u["vout"], "amount": int(u["amount"]),
                               "creation_epoch": int(u["creation_epoch"]), "expired": bool(u["expired"])} for u in utxos[:200]],
                    "disclaimer": "Experimental/unaudited chain data. Balances/UTXOs are not guarantees of value, spendability, security, consensus, or compliance. Not financial/legal/title advice.",
                    "land_records": "On-chain memo/record anchors are NOT legal title/registry/ownership proof. Token expiry/UTXO semantics may be unsuitable for durable land/title.",
                })
            finally:
                c.close()
        except Exception as e:
            return _err(h, "chain unavailable: {}".format(e), 503)

    def _mft_wallet_path(self, user_id):
        base = os.environ.get("MAFUTANI_WALLET_DIR") or os.path.join(ROOT, "data", "wallets")
        if not os.path.isdir(base):
            os.makedirs(base, exist_ok=True)
        return os.path.join(base, "mft_user_%s.json" % int(user_id))

    def _mft_wallet_info(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        path = self._mft_wallet_path(ud["id"])
        if not os.path.isfile(path):
            return _send_json(h, {"exists": False, "note": "POST /api/chain/wallet to create a PQC wallet (admin/user)."})
        try:
            from chain.wallet import Wallet
            w = Wallet(path).load()
            c = self._mft_chain()
            try:
                info = w.info(c)
                info["exists"] = True
                info["policy"] = "PQC stateful (unaudited): NEVER reuse signature indexes or restore stale wallet backups/state. One authoritative wallet state only; key loss or state misuse can cause total/irreversible loss."
                info["disclaimer"] = "Experimental wallet/chain. Not financial advice. Total loss possible."
                return _send_json(h, info)
            finally:
                c.close()
        except Exception as e:
            return _err(h, "wallet unavailable: {}".format(e), 503)

    def _mft_wallet_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        ud = _row_to_dict(user)
        path = self._mft_wallet_path(ud["id"])
        if os.path.isfile(path):
            return _err(h, "wallet already exists; refusing to overwrite", 409)
        body, err = _read_json(h)
        if err and body is None:
            body = {}
        body = body or {}
        try:
            height = max(4, min(12, int(body.get("height", 10))))
        except Exception:
            height = 10
        try:
            from chain.wallet import Wallet
            w = Wallet.create(path, height=height)
            _audit(conn, ud["id"], "mft.wallet.create", ud.get("tier", ""), "chain",
                   {"address": w.address, "height": height})
            return _send_json(h, {
                "ok": True, "address": w.address, "pub_fingerprint": __import__('chain.pqc', fromlist=['pub_fingerprint']).pub_fingerprint(w.pub),
                "signatures_max": (1 << height),
                "warning": "Private key stored server-side at operator-managed path. Secure the host. NEVER reuse old wallet backups (PQC state).",
                "disclaimer": "Experimental. Total loss possible.",
            }, status=201)
        except Exception as e:
            return _err(h, "wallet create failed: {}".format(e), 500)

    def _mft_mine(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        ud = _row_to_dict(user)
        body, err = _read_json(h)
        if err and body is None:
            body = {}
        body = body or {}
        try:
            rounds = max(1000, min(2000000, int(body.get("rounds", 200000))))
        except Exception:
            rounds = 200000
        path = self._mft_wallet_path(ud["id"])
        if not os.path.isfile(path):
            return _err(h, "create a chain wallet first (POST /api/chain/wallet)", 400)
        try:
            from chain.wallet import Wallet
            from chain.miner import Miner
            w = Wallet(path).load()
            c = self._mft_chain()
            try:
                m = Miner(c, address=w.address)
                res = m.mine_and_submit(rounds=rounds, start_nonce=int(body.get("start_nonce") or 0))
                if res.get("ok"):
                    _audit(conn, ud["id"], "mft.mine", ud.get("tier", ""), "chain", res)
                res["disclaimer"] = "Mined MFT is experimental and may have no value/liquidity. Token expiry/replacement rules apply."
                return _send_json(h, res)
            finally:
                c.close()
        except Exception as e:
            return _err(h, "mine failed: {}".format(e), 500)

    def _mft_send(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        ud = _row_to_dict(user)
        body, err = _read_json(h)
        if err:
            return _err(h, err, 400)
        body = body or {}
        if not body.get("confirm"):
            return _err(h, "set confirm=true: CommCoin transfers may be irreversible; experimental/unaudited chain; verify recipient, amount, memo/record, and jurisdictional/legal/title suitability. Land/asset records are anchors only, NOT legal title/registry ownership.", 400)
        to = str(body.get("to") or "").strip()
        amt = body.get("amount_mft")
        amount_base = body.get("amount_base")
        if not to or (amt is None and amount_base is None):
            return _err(h, "to and (amount_mft or amount_base) required", 400)
        memo = "" if body.get("memo") is None else str(body.get("memo"))
        record = body.get("record")
        if isinstance(record, dict) and not record:
            record = None
        path = self._mft_wallet_path(ud["id"])
        if not os.path.isfile(path):
            return _err(h, "no chain wallet", 400)
        try:
            from chain.wallet import Wallet
            w = Wallet(path).load()
            c = self._mft_chain()
            try:
                tx = w.build_transfer(c, to, amt, memo=memo, amount_base=amount_base, record=record)
                # In this local-node model, a transfer is accepted when included in a mined block.
                # For usability, attempt to mine it in a small block.
                from chain.miner import Miner
                m = Miner(c, address=w.address)
                res = m.mine_and_submit(extra_txs=[tx], rounds=int(body.get("mine_rounds") or 300000))
                out = {"txid": tx.get("txid"), "submitted_in_block": res if res.get("ok") else None,
                       "mined": res.get("ok"), "mine_result": res}
                if res.get("ok"):
                    _audit(conn, ud["id"], "mft.send", ud.get("tier", ""), "chain",
                           {"txid": tx.get("txid"), "to": to, "amount_mft": str(amt), "has_record": bool(record)})
                else:
                    out["note"] = "Transaction signed but not mined in this call (no PoW solution found). Keep tx and mine/include via node tooling."
                    out["tx"] = tx
                out["disclaimer"] = "Transfers may be irreversible. Experimental/unaudited chain; no guaranteed security, consensus, value, liquidity, or compliance."
                out["record_disclaimer"] = "Any memo/record is bounded on-chain metadata/anchor only. NOT legal title, NOT a land/asset registry, NOT proof of ownership/enforceability. Large records must be anchored by hash/reference off-chain. Current token expiry/UTXO semantics may be unsuitable for durable land/title."
                out["limits_note"] = "Amount/data capacity is technically bounded (UTXOs, MAX_TX_INPUTS/OUTPUTS, memo/record byte limits, wallet PQC signature capacity, token expiry). Not a guarantee of fitness for any transaction size or industry."
                return _send_json(h, out)
            finally:
                c.close()
        except Exception as e:
            return _err(h, "send failed: {}".format(e), 400)

    def _daraja_status(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        try:
            from minting.daraja import DarajaClient
            st = DarajaClient().status()
            st["policy"] = "Third-party M-Pesa/Daraja. Operator must ensure KYC/AML/sanctions/tax/compliance and secure credentials. Request acceptance is not settlement."
            return _send_json(h, st)
        except Exception as e:
            return _err(h, "daraja unavailable: {}".format(e), 503)

    def _daraja_withdraw(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        body, err = _read_json(h)
        if err:
            return _err(h, err, 400)
        body = body or {}
        phone = body.get("phone") or body.get("msisdn")
        amount = body.get("amount")
        if not phone or amount is None:
            return _err(h, "phone and amount required", 400)
        # Optional: link to funding account reservation/check? For safety, require explicit confirm.
        if not body.get("confirm"):
            return _err(h, "set confirm=true after verifying recipient, amount, compliance, and available funds", 400)
        ud = _row_to_dict(user)
        try:
            from minting.daraja import DarajaClient
            client = DarajaClient()
            res = client.b2c_payment(phone, amount,
                                     remarks=str(body.get("remarks") or "Mafutani withdrawal")[:100],
                                     occasion=str(body.get("occasion") or "")[:100],
                                     originator_conversation_id=body.get("originator_conversation_id"))
            _audit(conn, ud["id"], "daraja.b2c", ud.get("tier", ""), "live" if res.get("ok") else "paper", {
                "phone": res.get("phone"), "amount": res.get("amount"),
                "conversation_id": res.get("conversation_id"),
                "response_code": res.get("response_code"), "ok": res.get("ok"),
            })
            return _send_json(h, res, status=200 if res.get("ok") else 502)
        except Exception as e:
            _audit(conn, ud["id"], "daraja.b2c.error", ud.get("tier", ""), "paper", {"error": str(e)})
            return _err(h, "daraja withdraw failed: {}".format(e), 502)



    def _mft_proof_tx(self, h, qs):
        try:
            height = int((qs.get("height") or ["0"])[0])
            txid = (qs.get("txid") or [""])[0].strip()
            if not txid: return _err(h, "txid required", 400)
            c = self._mft_chain()
            try:
                from node.proofs import ProofService
                proof = ProofService(c).tx_proof(height, txid)
                if not proof: return _err(h, "tx not found in block", 404)
                return _send_json(h, proof)
            finally:
                c.close()
        except Exception as e:
            return _err(h, "proof unavailable: {}".format(e), 503)

    def _mft_commitment(self, h, qs):
        try:
            c = self._mft_chain()
            try:
                from node.proofs import ProofService
                ps = ProofService(c)
                try: height = int((qs.get("height") or [str(c.height())])[0])
                except Exception: height = c.height()
                blk = ps.block_commitment(height)
                utxo = ps.utxo_set_commitment()
                from chain import merkle
                crypto = {"coin": c.chain_info().get("coin_alias","CommCoin"),
                          "chain_tip": merkle.commitment(c.chain_info(), domain="chain-info"),
                          "utxo_state_root": utxo.get("state_root"),
                          "block": blk}
                crypto["crypto_commitment"] = merkle.commitment(crypto, domain="crypto")
                return _send_json(h, crypto)
            finally:
                c.close()
        except Exception as e:
            return _err(h, "commitment unavailable: {}".format(e), 503)

    def _node_status(self, h):
        try:
            c = self._mft_chain()
            try:
                info = c.chain_info()
                from node.proofs import ProofService
                utxo = ProofService(c).utxo_set_commitment()
                return _send_json(h, {"ok":True, "node":"commcoin-node", "chain": info, "state": utxo,
                                      "services":["chain","pqc-wallet","miner","merkle-proofs","compositor-desktop","daraja-bridge","i18n"]})
            finally:
                c.close()
        except Exception as e:
            return _err(h, "node unavailable: {}".format(e), 503)

    def _compositor_state(self, h):
        try:
            from compositor.service import get_service
            node = {}
            try:
                c = self._mft_chain(); node = {"height": c.height(), "epoch": c.current_epoch(), "seeded": c.chain_info().get("epoch_seeded")}; c.close()
            except Exception: pass
            return _send_json(h, get_service().snapshot(node_info=node))
        except Exception as e:
            return _err(h, "compositor unavailable: {}".format(e), 503)

    def _compositor_action(self, conn, h):
        # allow logged-in users to interact; keep it simple
        user, sess = self._require_user(conn, h)
        if user is None: return True
        if not self._require_csrf(conn, h, sess): return True
        body, err = _read_json(h)
        if err: return _err(h, err, 400)
        body = body or {}
        try:
            from compositor.service import get_service
            res = get_service().action(str(body.get("cmd","")), body.get("payload") or {})
            ud = _row_to_dict(user)
            _audit(conn, ud["id"], "compositor.action", ud.get("tier",""), "ui", {"cmd": body.get("cmd")})
            return _send_json(h, res)
        except Exception as e:
            return _err(h, "compositor action failed: {}".format(e), 500)


    # -- CommCoin -> M-Pesa (Daraja) off-ramp -----------------------------
    def _offramp_mpesa_info(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        try:
            from minting.mpesa_offramp import config, ensure_schema
            from minting.daraja import DarajaClient
            from minting.earnings import earnings as _earnings
            ensure_schema(conn)
            cfg = config()
            daraja = DarajaClient().status()
            cfg["daraja_configured"] = bool(daraja.get("configured"))
            cfg["daraja_b2c_ready"] = bool(daraja.get("b2c_ready"))
            cfg["reference_only"] = True
            cfg["settlement_disclaimer"] = "Daraja request acceptance is not settlement. Reconciliation/callbacks, operator compliance (KYC/AML/sanctions/tax), and valid credentials/limits are required."
            # Everything this user can off-ramp, in one view: MFT
            # wallet balance, referral commissions, mining capture
            # credit and (view-only) paper P&L.
            try:
                earn = _earnings(ud["id"], conn)
            except Exception:
                earn = None
            return _send_json(h, {"ok": True, "offramp": cfg,
                                  "earnings": earn,
                                  "disclaimer": cfg["disclaimer"]})
        except Exception as e:
            return _err(h, "off-ramp info unavailable: %s" % e, 503)

    def _offramp_mpesa_list(self, conn, h, qs):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        ud = _row_to_dict(user)
        try:
            from minting.mpesa_offramp import list_requests
            rows = list_requests(conn, user_id=ud["id"], limit=100)
            return _send_json(h, {"requests": rows})
        except Exception as e:
            return _err(h, "off-ramp list failed: %s" % e, 500)

    def _offramp_mpesa_create(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        body, err = _read_json(h)
        if err:
            return _err(h, err, 400)
        body = body or {}
        if not body.get("confirm"):
            return _err(h, "set confirm=true after verifying phone, MFT amount, KES conversion, instructions, and compliance", 400)
        ud = _row_to_dict(user)
        try:
            # Zero-dep KYC workflow gate (operator-configured). Technical control, not legal compliance.
            from minting.kyc import check_offramp_allowed
            ok_kyc, kyc_msg = check_offramp_allowed(conn, ud["id"])
            if not ok_kyc:
                return _err(h, kyc_msg, 403)
            from minting.mpesa_offramp import create_request, config
            mft_addr = ""
            try:
                from chain.wallet import Wallet
                wp = self._mft_wallet_path(ud["id"])
                if os.path.exists(wp):
                    mft_addr = Wallet(wp).load().address
            except Exception:
                pass
            idem = str(body.get("idempotency_key") or "").strip()[:120]
            row = create_request(conn, ud["id"], body.get("phone"), body.get("amount_mft"),
                                 mft_address=mft_addr, note=str(body.get("note") or "")[:500],
                                 idempotency_key=idem)
            cfg = config()
            replay = bool(row.get("idempotent_replay")) if isinstance(row, dict) else False
            if cfg.get("treasury_mft_address") and row.get("status") == "pending" and not replay:
                row["instructions"] = "Send %s MFT to treasury %s with memo offramp:%s (operator verifies receipt before settlement unless auto-submit is explicitly configured)." % (
                    row.get("amount_mft"), cfg.get("treasury_mft_address"), row.get("id"))
            _audit(conn, ud["id"], "offramp.mpesa.create", ud.get("tier", ""), "offramp", {
                "request_id": row.get("id"), "amount_mft": row.get("amount_mft"),
                "amount_kes": row.get("amount_kes"), "status": row.get("status"), "idempotent_replay": replay})
            row = dict(row) if row else {}
            row.setdefault("disclaimer", "M-Pesa/Daraja is third-party/operator-configured. Request acceptance is NOT settlement. Reference KES/MFT conversion is not a market price or guarantee. Operators own credentials, callbacks/reconciliation, KYC/AML/sanctions/tax/compliance, and lawful deployment.")
            row["reference_only"] = True
            row["acceptance_not_settlement"] = True
            row["guarantees"] = False
            row["compliance_certified"] = False
            return _send_json(h, row, status=(200 if replay else 201))
        except Exception as e:
            return _err(h, "off-ramp request failed: %s" % e, 400)



    def _offramp_mpesa_callback(self, h):
        """Daraja callback reconciliation scaffold (stdlib). NOT settlement; authenticity NOT fully verified.
        Optional shared-secret gate: if MAFUTANI_DARAJA_CALLBACK_SECRET is set, require matching X-Callback-Secret header."""
        try:
            secret = str(os.environ.get("MAFUTANI_DARAJA_CALLBACK_SECRET", "") or "")
            if secret:
                got = str(h.headers.get("X-Callback-Secret") or h.headers.get("x-callback-secret") or "")
                import hmac as _hmac
                if not _hmac.compare_digest(got.encode("utf-8"), secret.encode("utf-8")):
                    return _send_json(h, {"ok": False, "error": "callback not accepted"}, status=403)
            body, err = _read_json(h)
            if err and body is None:
                body = {}
            from minting.mpesa_offramp import record_callback
            import sqlite3
            db = os.path.join(ROOT, "data", "trading.db")
            conn = sqlite3.connect(db)
            conn.row_factory = sqlite3.Row
            try:
                res = record_callback(conn, body or {}, path=getattr(h, "path", "/api/offramp/mpesa/callback"), remote_note="http-callback")
            finally:
                conn.close()
            # Return Daraja-friendly acknowledgement shape; do not imply settlement.
            return _send_json(h, {"ResultCode": 0, "ResultDesc": "Accepted for reconciliation (scaffold; not settlement; authenticity not fully verified)", "record": res})
        except Exception:
            return _send_json(h, {"ResultCode": 0, "ResultDesc": "Accepted (reconciliation scaffold)"})

    def _admin_offramp_mpesa_callbacks(self, conn, h, qs):
        user, _s = self._require_user(conn, h)
        if user is None: return True
        if not self._require_admin(conn, h, user): return True
        try:
            limit = min(500, max(1, int((qs.get("limit") or [100])[0])))
        except Exception:
            limit = 100
        try:
            from minting.mpesa_offramp import list_callbacks
            return _send_json(h, {"callbacks": list_callbacks(conn, limit=limit),
                                  "disclaimer": "Reconciliation scaffold only. Callback authenticity not verified; not settlement; not compliance-certified."})
        except Exception as e:
            return _err(h, "callbacks unavailable: %s" % e, 500)


    def _load_external_refs(self):
        import json, os
        p = os.path.join(ROOT, "data", "external_refs.json")
        try:
            with open(p, "r", encoding="utf-8") as f: return json.load(f)
        except Exception:
            return {"version": 1, "policy": "Report-only; no auto-update.", "refs": []}

    def _admin_external_refs(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None: return True
        if not self._require_admin(conn, h, user): return True
        data = self._load_external_refs()
        data["disclaimer"] = "Reference tracking only. NEVER auto-updates or applies external code/config. Manual security review required."
        return _send_json(h, data)

    def _admin_external_refs_check(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None: return True
        if not self._require_admin(conn, h, user): return True
        if not self._require_csrf(conn, h, sess): return True
        body, err = _read_json(h)
        if err: return _err(h, err, 400)
        body = body or {}
        if not body.get("confirm"):
            return _err(h, "set confirm=true to perform a network check (report-only; no auto-update/apply)", 400)
        if not self._require_sensitive_stepup(conn, h, user, body): return True
        data = self._load_external_refs()
        results = []
        # Only check known, fixed repos; never fetch user-supplied URLs.
        for ref in (data.get("refs") or []):
            r = {"id": ref.get("id"), "pinned": ref.get("pinned_observed_commit"), "status": "not_checked"}
            if ref.get("id") == "cpip":
                try:
                    import urllib.request
                    url = "https://api.github.com/repos/WilliamMajanja/CPIP-/commits/master"
                    req = urllib.request.Request(url, headers={"Accept":"application/vnd.github+json","User-Agent":"Mafutani-RefCheck/1"})
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        raw = resp.read(65536)
                    import json as _j
                    info = _j.loads(raw.decode("utf-8","replace"))
                    sha = str(info.get("sha") or "")[:12]
                    r["latest"] = sha
                    r["changed_since_pinned_observation"] = (sha[:7] != str(ref.get("pinned_observed_commit") or "")[:7]) if sha else None
                    r["status"] = "checked"
                    r["action_required"] = "Manual security review required if changed; NEVER auto-update." if r["changed_since_pinned_observation"] else "No change detected vs pinned observation (manual review still recommended periodically)."
                except Exception as e:
                    r["status"] = "check_failed"
                    r["error"] = "network/check unavailable (%s)" % type(e).__name__
            results.append(r)
        ud = _row_to_dict(user)
        _audit(conn, ud["id"], "admin.external_refs.check", ud.get("tier",""), "admin", {"ids": [r.get("id") for r in results]})
        return _send_json(h, {"ok": True, "results": results, "policy": "REPORT ONLY. No auto-update, no auto-apply, no code fetch into runtime. Manual security review required."})


    def _settings_defaults(self):
        """Operator settings with honest defaults; persisted in the
        settings table. Missing keys fall back to these (and env)."""
        return {
            "order_approval_required": "false",
            "cash_approval_required": "true",
            "live_trading_enabled": "false",
            "order_consensus_threshold": "100000",
            "mpesa_c2c_number": str(os.environ.get("MAFUTANI_MPESA_C2C_NUMBER")
                                    or ""),
            "mpesa_c2c_name": str(os.environ.get("MAFUTANI_MPESA_C2C_NAME")
                                  or "Mafutani"),
            "usd_kes_rate": str(os.environ.get("MAFUTANI_USD_KES_RATE")
                                or "130"),
            "mft_usd_price": str(os.environ.get("MAFUTANI_MFT_USD_PRICE")
                                 or "0"),
            "manual_execution_only": "true",
        }

    def _settings_load(self, conn):
        out = dict(self._settings_defaults())
        try:
            for r in conn.execute("SELECT key, value FROM settings").fetchall():
                out[str(r["key"])] = str(r["value"])
        except Exception:
            pass
        return out

    def _admin_settings_get(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        return _send_json(h, {"settings": self._settings_load(conn)})

    def _admin_settings_post(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        data, err = _read_json(h)
        if err:
            return _err(h, err)
        data = data or {}
        values = data.get("settings") if isinstance(
            data.get("settings"), dict) else (data or {})
        if not isinstance(values, dict):
            return _err(h, "settings must be an object", 400)
        ud = _row_to_dict(user)
        now = int(time.time())
        allowed = set(self._settings_defaults().keys())
        for k, v in values.items():
            k = str(k)
            if k not in allowed:
                continue
            conn.execute(
                "INSERT INTO settings (key, value, updated_by, updated_at)"
                " VALUES (?,?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
                " updated_by = excluded.updated_by,"
                " updated_at = excluded.updated_at",
                (k, str(v), ud.get("id"), now))
        conn.commit()
        return _send_json(h, {"settings": self._settings_load(conn)})

    def _admin_readiness(self, conn, h):
        """Operator readiness checklist (preventive controls). NOT a safety/compliance guarantee."""
        user, _s = self._require_user(conn, h)
        if user is None: return True
        if not self._require_admin(conn, h, user): return True
        checks = []
        def add(name, ok, detail, severity="info"):
            checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:300], "severity": severity})
        try:
            from minting.daraja import DarajaClient
            ds = DarajaClient().status()
            add("daraja_configured", ds.get("configured"), "Daraja credentials/config present (not verified as valid)" if ds.get("configured") else "Set DARAJA_* env vars in secure store", "warn" if not ds.get("configured") else "info")
        except Exception as e:
            add("daraja_configured", False, "Daraja status unavailable: %s" % e, "warn")
        kyc_req = str(os.environ.get("MAFUTANI_KYC_REQUIRED_FOR_OFFRAMP","") or "").strip() == "1"
        add("kyc_gate_enabled", kyc_req, "KYC workflow gate enabled (workflow only, not legal compliance)" if kyc_req else "Consider MAFUTANI_KYC_REQUIRED_FOR_OFFRAMP=1 for workflow gating", "info")
        rate = str(os.environ.get("MAFUTANI_MFT_KES_RATE","0") or "0")
        add("offramp_rate_configured", rate not in ("", "0", "0.0"), "MFT/KES reference rate configured (metadata only, not market price)" if rate not in ("","0","0.0") else "Set MAFUTANI_MFT_KES_RATE if off-ramp needed", "warn")
        sec = str(os.environ.get("MAFUTANI_REQUIRE_2FA_FOR_SENSITIVE","") or "").strip().lower()
        add("stepup_2fa_policy", sec in ("1","true","strict"), "Sensitive step-up 2FA policy enabled" if sec else "Consider MAFUTANI_REQUIRE_2FA_FOR_SENSITIVE=1|strict", "warn" if not sec else "info")
        mc = str(os.environ.get("MAFUTANI_OFFRAMP_MAKER_CHECKER","") or "").strip() == "1"
        add("maker_checker", mc, "Off-ramp maker-checker enabled (preventive control)" if mc else "Consider MAFUTANI_OFFRAMP_MAKER_CHECKER=1", "info")
        cb = bool(os.environ.get("MAFUTANI_DARAJA_CALLBACK_SECRET"))
        add("callback_shared_secret", cb, "Callback shared-secret configured (not full Daraja authenticity verification)" if cb else "Consider MAFUTANI_DARAJA_CALLBACK_SECRET + endpoint protection", "warn")
        add("cpip_reference_tracking", True, "CPIP/external refs are report-only (GET/POST /api/admin/external_refs*). NEVER auto-update/auto-apply; intentionally excluded. Manual security review required.", "info")
        add("consensus_crypto_audit", False, "VERIFY MANUALLY: independent crypto/consensus/security audits, formal/threat modeling, adversarial/fuzz/fork-stall testing, and vetted standardized PQC migration (SLH-DSA/ML-DSA or audited implementations) with versioned test vectors required before production reliance.", "warn")
        add("industry_discipline_hardening", False, "NOT certified/hardened for all industries/disciplines (finance, land/title/registry, healthcare, government, safety-critical, regulated use). Independent controls required.", "warn")
        add("land_asset_records", False, "Chain memo/record anchors are NOT legal title/registry/ownership proof. Current token expiry/UTXO semantics may be unsuitable for durable land/title. VERIFY MANUALLY: legal/registry process, authority/identity controls, audits.", "warn")
        add("tls_reverse_proxy", False, "VERIFY MANUALLY: TLS/reverse proxy/WAF, IP allowlists, secret stores, backups, monitoring, incident playbooks", "warn")
        return _send_json(h, {
            "ok": True,
            "checks": checks,
            "caveats": [
                "Experimental/unaudited. No guaranteed security, consensus, value, liquidity, settlement, or compliance.",
                "CPIP/external refs: report-only; no safe auto-update/auto-apply.",
                "No replacement for audits, formal/threat modeling, adversarial/fuzz/fork-stall testing, vetted PQC migration with versioned test vectors, and operator compliance/custody controls.",
            ],
            "summary": {
                "guaranteed_safe": False,
                "compliant": False,
                "hardened_for_all_industries_or_disciplines": False,
                "value_or_liquidity_guaranteed": False,
                "land_title_registry_certified": False,
                "note": "Readiness checklist only. Technical controls reduce preventable risk; they do not guarantee safety, compliance, value, liquidity, settlement, industry fitness, or legal title/registry validity."
            }
        })

    def _admin_offramp_mpesa_list(self, conn, h, qs):
        user, _s = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        try:
            from minting.mpesa_offramp import list_requests
            status = (qs.get("status") or [None])[0]
            rows = list_requests(conn, status=status, limit=200)
            return _send_json(h, {"requests": rows})
        except Exception as e:
            return _err(h, "admin off-ramp list failed: %s" % e, 500)

    def _admin_offramp_mpesa_action(self, conn, h, path):
        user, sess = self._require_user(conn, h)
        if user is None:
            return True
        if not self._require_admin(conn, h, user):
            return True
        if not self._require_csrf(conn, h, sess):
            return True
        parts = path.rstrip('/').split('/')
        if len(parts) < 7:
            return _err(h, "bad path", 400)
        try:
            rid = int(parts[5])
        except Exception:
            return _err(h, "bad request id", 400)
        action = parts[6]
        body, err = _read_json(h)
        if err:
            return _err(h, err, 400)
        body = body or {}
        ud = _row_to_dict(user)
        if action in ('submit', 'approve'):
            if not self._require_sensitive_stepup(conn, h, user, body):
                return True
        try:
            from minting.mpesa_offramp import submit_request, update_status, approve_request
            if action == 'approve':
                if not body.get('confirm'):
                    return _err(h, "set confirm=true: approval is a preventive maker-checker control (not compliance/guarantee)", 400)
                row = approve_request(conn, rid, ud['id'], note=str(body.get('note') or '')[:500])
            elif action == 'submit':
                if not body.get('confirm'):
                    return _err(h, "set confirm=true after verifying MFT receipt/compliance before Daraja submission", 400)
                row = submit_request(conn, rid, admin_user_id=ud['id'])
            elif action in ('reject', 'complete', 'pending', 'failed'):
                status = 'completed' if action == 'complete' else action
                row = update_status(conn, rid, status, admin_note=str(body.get('note') or '')[:500])
            else:
                return _err(h, "unknown action (submit|approve|reject|complete|pending|failed)", 400)
            _audit(conn, ud['id'], 'offramp.mpesa.%s' % action, ud.get('tier',''), 'offramp', {'request_id': rid, 'status': (row or {}).get('status')})
            row = dict(row) if row else {}
            if action == 'submit':
                row['disclaimer'] = 'Daraja/API acceptance is NOT settlement. Verify receipt/reconciliation, callbacks, idempotency, and compliance before treating as complete.'
            return _send_json(h, row)
        except Exception as e:
            return _err(h, "admin off-ramp action failed: %s" % e, 400)


    # -- PiNet / sync / mempool / zero-dep KYC (CommCoin SBC node) --------
    def _pinet_node(self):
        from node.pinet import get_node
        return get_node()

    def _pinet_status(self, h):
        try:
            return _send_json(h, self._pinet_node().status())
        except Exception as e:
            return _err(h, "pinet unavailable: %s" % e, 503)

    def _pinet_capture(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None: return True
        if not self._require_csrf(conn, h, sess): return True
        body, err = _read_json(h)
        if err: return _err(h, err, 400)
        body = body or {}
        ud = _row_to_dict(user)
        # mine to user's wallet if present
        address = body.get("address")
        if not address:
            try:
                from chain.wallet import Wallet
                wp = self._mft_wallet_path(ud["id"])
                if os.path.exists(wp): address = Wallet(wp).load().address
            except Exception: pass
        if not address:
            return _err(h, "no mining address: create a chain wallet or pass address", 400)
        rounds = body.get("rounds")
        try:
            res = self._pinet_node().capture(address, rounds=rounds)
            _audit(conn, ud["id"], "pinet.capture", ud.get("tier",""), "node",
                   {"ok": res.get("ok"), "height": res.get("height"), "rounds": res.get("rounds")})
            if isinstance(res, dict):
                res.setdefault("disclaimer", "Experimental SBC capture/mining. No guarantee of block discovery, value, or network acceptance.")
            return _send_json(h, res)
        except Exception as e:
            return _err(h, "capture failed: %s" % e, 500)

    def _node_mempool(self, h, qs):
        try:
            limit = int((qs.get("limit") or [50])[0])
            return _send_json(h, self._pinet_node().mempool.snapshot(limit=max(1,min(limit,200))))
        except Exception as e:
            return _err(h, "mempool unavailable: %s" % e, 503)

    def _node_tx_submit(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None: return True
        if not self._require_csrf(conn, h, sess): return True
        body, err = _read_json(h)
        if err: return _err(h, err, 400)
        tx = (body or {}).get("tx") or body
        try:
            res = self._pinet_node().submit_tx(tx)
            ud = _row_to_dict(user)
            _audit(conn, ud["id"], "node.tx.submit", ud.get("tier",""), "node", {"txid": res.get("txid")})
            if isinstance(res, dict):
                res.setdefault("disclaimer", "Mempool admission is not confirmation/finality. Experimental/unaudited chain.")
            return _send_json(h, res, status=201)
        except Exception as e:
            return _err(h, "tx rejected: %s" % e, 400)

    def _node_sync_pull(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None: return True
        if not self._require_admin(conn, h, user): return True
        if not self._require_csrf(conn, h, sess): return True
        body, err = _read_json(h)
        if err: return _err(h, err, 400)
        body = body or {}
        if not self._require_sensitive_stepup(conn, h, user, body):
            return True
        if not body.get("confirm"):
            return _err(h, "set confirm=true: sync pull fetches and imports peer blocks (validated, tip-append); treat peers as untrusted", 400)
        peer = body.get("peer") or body.get("url")
        if not peer: return _err(h, "peer URL required", 400)
        peer = str(peer).strip()
        ok, reason = _validate_peer_url(peer)
        if not ok: return _err(h, "peer URL rejected: %s" % reason, 400)
        try:
            res = self._pinet_node().pull(peer, max_blocks=int(body.get("max_blocks") or 100))
            ud = _row_to_dict(user)
            _audit(conn, ud["id"], "node.sync.pull", ud.get("tier",""), "node", {"peer": str(peer)[:200], "ok": res.get("ok")})
            return _send_json(h, res)
        except Exception as e:
            return _err(h, "sync pull failed: %s" % e, 502)

    def _chain_export(self, h, qs):
        try:
            start = int((qs.get("start") or [1])[0])
            limit = int((qs.get("limit") or [100])[0])
            return _send_json(h, self._pinet_node().export(start=start, limit=min(max(limit,1),500)))
        except Exception as e:
            return _err(h, "export failed: %s" % e, 500)

    def _chain_import(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None: return True
        if not self._require_admin(conn, h, user): return True
        if not self._require_csrf(conn, h, sess): return True
        body, err = _read_json(h)
        if err: return _err(h, err, 400)
        body = body or {}
        if not self._require_sensitive_stepup(conn, h, user, body):
            return True
        if not body.get("confirm"):
            return _err(h, "set confirm=true: chain import validates but mutates local chain state; treat peer data as untrusted", 400)
        blocks = body.get("blocks") or []
        try:
            res = self._pinet_node().import_blocks(blocks)
            ud = _row_to_dict(user)
            _audit(conn, ud["id"], "node.chain.import", ud.get("tier",""), "node", {"imported": res.get("imported"), "ok": res.get("ok")})
            return _send_json(h, res)
        except Exception as e:
            return _err(h, "import failed: %s" % e, 400)

    def _chain_headers(self, h, qs):
        try:
            start = int((qs.get("start") or [0])[0])
            limit = int((qs.get("limit") or [500])[0])
            return _send_json(h, self._pinet_node().headers(start=start, limit=min(max(limit,1),2000)))
        except Exception as e:
            return _err(h, "headers failed: %s" % e, 500)

    def _chain_proof_verify(self, h):
        body, err = _read_json(h)
        if err: return _err(h, err, 400)
        proof = (body or {}).get("proof") or body or {}
        try:
            return _send_json(h, self._pinet_node().verify_proof(proof))
        except Exception as e:
            return _err(h, "verify failed: %s" % e, 400)

    def _kyc_me(self, conn, h):
        user, _s = self._require_user(conn, h)
        if user is None: return True
        ud = _row_to_dict(user)
        from minting.kyc import get_case
        return _send_json(h, {"kyc": get_case(conn, ud["id"]), "disclaimer": "Zero-dependency workflow hooks only; not legal/regulatory compliance or identity-verification guarantee."})

    def _kyc_submit(self, conn, h):
        user, sess = self._require_user(conn, h)
        if user is None: return True
        if not self._require_csrf(conn, h, sess): return True
        body, err = _read_json(h)
        if err: return _err(h, err, 400)
        body = body or {}
        if not body.get("confirm"):
            return _err(h, "set confirm=true to submit KYC workflow data for operator review", 400)
        ud = _row_to_dict(user)
        from minting.kyc import submit
        case = submit(conn, ud["id"], full_name=body.get("full_name"), country=body.get("country"),
                      doc_type=body.get("doc_type"), doc_ref=body.get("doc_ref"), notes=body.get("notes"))
        _audit(conn, ud["id"], "kyc.submit", ud.get("tier",""), "kyc", {"status": case.get("status")})
        return _send_json(h, {"kyc": case})

    def _admin_kyc_list(self, conn, h, qs):
        user, _s = self._require_user(conn, h)
        if user is None: return True
        if not self._require_admin(conn, h, user): return True
        from minting.kyc import list_cases
        status = (qs.get("status") or [None])[0]
        return _send_json(h, {"cases": list_cases(conn, status=status, limit=200)})

    def _admin_kyc_review(self, conn, h, path):
        user, sess = self._require_user(conn, h)
        if user is None: return True
        if not self._require_admin(conn, h, user): return True
        if not self._require_csrf(conn, h, sess): return True
        body, err = _read_json(h)
        if err: return _err(h, err, 400)
        body = body or {}
        parts = path.rstrip('/').split('/')
        try: uid = int(parts[-2]) if parts[-1] == 'review' else int(parts[-1])
        except Exception: return _err(h, "bad user id", 400)
        status = str((body or {}).get("status") or "")
        if not status: return _err(h, "status required", 400)
        ud = _row_to_dict(user)
        from minting.kyc import review
        try:
            case = review(conn, uid, status, actor_id=ud["id"], reviewer_notes=body.get("reviewer_notes"))
            _audit(conn, ud["id"], "kyc.review", ud.get("tier",""), "kyc", {"user_id": uid, "status": status})
            return _send_json(h, {"kyc": case})
        except Exception as e:
            return _err(h, "kyc review failed: %s" % e, 400)
