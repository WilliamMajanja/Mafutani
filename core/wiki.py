"""Operator wiki served by /api/policies (Python nodes).

The Netlify port serves the same articles from netlify/functions/lib/
wiki.ts; this module keeps the self-hosted nodes (Raspberry Pi edge,
pinet-alpha) in sync so no deployment shows an empty wiki. Article URLs
resolve to the request host at serve time ({{SITE_URL}}), never to a
hardcoded domain.
"""

URL_TOKEN = "{{SITE_URL}}"


def _articles():
    A = lambda slug, title, category, body: {  # noqa: E731
        "slug": slug, "title": title, "category": category, "body": body}
    return [
        A("start", "Start here: environments and modes", "Start here",
"""Two environments share one codebase:

LOCAL / RASPBERRY PI / EDGE NODE
- Python app: python3 app.py
- URL: http://localhost:8000 (tailnet: https://<node>.ts.net)
- Trading mode: PAPER by default
- Data: local SQLite + local chain/mft.db
- Service: systemctl status mafutani-edge

HOSTED
- Netlify SPA + functions, Neon Postgres
- URL: {{SITE_URL}}
- Trading mode: LIVE-ONLY (paper order entry returns 403)
- CommCoin / long memory: proxied to CHAIN_API_URL (the edge node)

Never assume a feature works in both. Check the footer mode and
/api/status first."""),
        A("login", "Troubleshooting: cannot log in", "Troubleshooting",
"""Symptoms: "invalid credentials", page returns to login.

- The hosted app and each edge node keep their OWN user table. An
  account created on the Pi does not exist on Netlify, and vice versa.
- Accounts are provisioned by the operator (signup requires the invite
  flow or admin creation). Ask the operator for access.
- 401 on /api/me after a service restart: your session row may have
  expired or the database was re-seeded. Log in again.
- TOTP enabled: use the 6-digit code or a recovery code.
- External (non-@local) accounts never have a known default password.
"""),
        A("dashboard", "Dashboard, equity and P&L", "Trading",
"""Equity = cash + securities market value + CommCoin value (only when
an operator-set MFT/USD price exists; reference metadata alone is
excluded).

- "chain not connected" on the CommCoin card means the chain service
  call failed: check /api/chain/info and the wallet (POST
  /api/chain/wallet once to create the PQC wallet).
- M-Pesa deposits are credited when an admin confirms the transaction
  code; the C2C number comes from Admin Console > Save controls.
- The assets browser excludes synthetic books when the node runs a real
  tick source; enable MAFUTANI_ALLOW_SYNTHETIC_QUOTES=1 to override."""),
        A("orders", "Troubleshooting: orders disabled or rejected",
           "Troubleshooting",
"""Paper is the default venue. Live orders require a configured venue
(Alpaca/Nautilus/MT5 bridge), live trading enabled for the tier, and
admin approval when order_approval_required is set.

- 403 on paper entry: you are on the hosted (live-only) deployment.
- voided: risk limits (max notional/position/daily loss) or admin
  rejection; the reason is in the order row.
- MANUAL venue: admin approves and records the fill."""),
        A("mt5", "MT5 bridge: deprecated and opt-in", "Live venues",
"""MT5 is deprecated but retained behind
MAFUTANI_ALLOW_DEPRECATED_MT5=1. Live routing prefers Alpaca -> Nautilus
-> MT5. Configure MT5_BRIDGE_URL/TOKEN on the bridge host and test via
the Admin Console "Test MT5 bridge" button."""),
        A("alpaca", "Alpaca live venue: setup and troubleshooting",
           "Live venues",
"""Set ALPACA_API_KEY/ALPACA_API_SECRET (paper key for paper). The
venue adapter reports configured/live state in Admin Console > Venue
adapters. Order routing records the venue's own order id in
orders.venue_order_id so cancels reach the exchange."""),
        A("commcoin", "CommCoin: node, wallet and hosted proxy",
           "CommCoin",
"""Each Python node runs its own chain (chain/mft.db). The hosted app
proxies /api/chain/*, /api/history and /api/inference/longterm to
CHAIN_API_URL.

- Create the per-user PQC wallet once: POST /api/chain/wallet.
- Stateful PQC: NEVER reuse signature indexes or restore stale wallet
  backups; the wallet fails safe instead of double-signing.
- Epoch seeding is deterministic protocol metadata; the USD reference
  value is config metadata, not a market price."""),
        A("pi", "Raspberry Pi operations", "Operations",
"""systemd units: mafutani-edge (app + stream), mafutani-hailo-sidecar
(NPU telemetry), mafutani-microblock (share mining). All are enabled
for boot with Restart=on-failure.

- Stream: MAFUTANI_TICKS_SOURCE=coinbase, ticker+matches channels,
  symbol list via MAFUTANI_TICKS_SYMBOLS.
- Tailscale: one `tailscale up` at a time (a re-run invalidates the
  previous auth URL); `tailscale serve --bg 8000` provides HTTPS/wss
  over the tailnet.
- sddm auto-login: /etc/sddm.conf.d/autologin.conf (User + Session);
  zz-plasma-default.conf holds the default X11 session."""),
        A("deploy", "Netlify and Neon deployment", "Operations",
"""Push to main -> Netlify builds (npm run build) and deploys; the
Python edge code ships to the node by rsync + systemctl restart. Neon
receives aggregated 1m checkpoints via token-gated
/api/stream/checkpoints; hot ticks stay local (SQLite/QuestDB).

Env on Netlify: CHAIN_API_URL (edge), CHAIN_API_TOKEN, MAFUTANI_STREAM_URL
(edge HTTPS URL for the hosted tick tape)."""),
        A("stream", "Tick stream: transports and degradation",
           "Reference",
"""The edge publishes tick-by-tick data over WS (/ws/ticks) and SSE
(/sse/ticks), plus /api/stream/status. The client tries WS, then SSE,
then falls back to /api/quotes polling and shows STREAM DEGRADED
honestly. Latency shown is server-measured (hub avg); the client-side
fallback is corrected for clock skew. Long-memory tiers (1m/1h/1d)
support 1..30 year reads via /api/history."""),
        A("longmemory", "Long memory and 30y inference", "Reference",
"""Every node tiers closed 1m bars into 1h and 1d with retention up to
40 years (MAFUTANI_HISTORY_*_YEARS). /api/history?symbol=X&years=30
serves the window; /api/inference/longterm projects 30 years forward
via block bootstrap with volatility clustering. Inference is NOT a
forecast; it is refused when <1 year of real daily history exists."""),
        A("marketdata", "Market data, zones and consolidation bases",
           "Reference",
"""Real Coinbase books cover BTC/ETH/SOL/XRP/DOGE/ADA/LTC/LINK/AVAX/
DOT/BCH vs USD (+USDT pairs). Everything else is synthetic unless a
venue route exists, and synthetic books are excluded from user-facing
screens on live nodes. Consolidation bases (ports/SEZs/dry ports) are
informational context only -- not legal title or registry data."""),
        A("research", "Screener, analysis, anomalies and backtests",
           "Research",
"""Screener/analysis/anomalies run the same engine over stored candles.
Backtests run per strategy over candles_1m; strategies that need the
order book (e.g. book imbalance) refuse candle-only backtests. Every
verdict is styled only when statistically meaningful; "no edge" is
never rendered green."""),
        A("journal", "Journal and reconciliation", "Trading",
"""Every trade, cash movement, UX action and admin change is journaled.
Filter by kind/symbol/strategy; export CSV. Reconciliation compares
fills vs orders vs cash movements; gaps show as missing journal
entries on the Admin Console."""),
        A("security", "Security, access and incident response",
           "Security",
"""Session auth + CSRF on mutating flows, admin gates, 2FA, audit log,
rate limits. Hardening baseline (CPIP-informed) is report-only. On
incident: revoke sessions (Admin Console), rotate credentials,
review /api/admin/audit, and consult docs/SECURITY_CVE_FINGERPRINT.md."""),
        A("approvals", "Trade approvals and admin consensus", "Trading",
"""When order_approval_required is on, live orders wait for admin
approval. Large-move threshold triggers multi-admin consensus. The
pending queue is on the Admin Console; rejection voids the order with
the reason recorded."""),
    ]


def wiki_articles(site_url=""):
    """Articles with {{SITE_URL}} resolved to the serving host."""
    resolved = site_url or ""
    out = []
    for a in _articles():
        b = dict(a)
        b["body"] = b["body"].replace(URL_TOKEN, resolved)
        out.append(b)
    return out
