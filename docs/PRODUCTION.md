# Production configuration

This deployment (Netlify + Neon Postgres) is complete for paper trading and
market research. Two capabilities depend on operator-run services that cannot
run inside a Netlify Function. This file is the checklist for turning them on.

## 1. Required environment (Netlify, production/functions scope)

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | Neon pooled Postgres URL |
| `DATABASE_URL_UNPOOLED` | Direct URL for migrations |
| `ADMIN_SETUP_TOKEN` | Header `x-admin-token` for `/api/admin/init` and `/api/admin/seed` |
| `GLOBAL_ADMIN_EMAILS` | Comma-separated bootstrap admin emails |
| `GLOBAL_ADMIN_PASSWORD` | Bootstrap password used by the seed endpoint |
| `MT5_BRIDGE_URL` | HTTPS URL of the MT5 bridge (DEPRECATED — legacy only) |
| `MT5_BRIDGE_TOKEN` | Shared bridge token (DEPRECATED — legacy only) |
| `NAUTILUS_BRIDGE_URL` | HTTPS URL of the NautilusTrader edge worker (supported live path) |
| `NAUTILUS_BRIDGE_TOKEN` | Shared worker token |
| `MAFUTANI_CHECKPOINT_TOKEN` | Operator secret for `POST /api/stream/checkpoints` (edge candle batches) |
| `MAFUTANI_STREAM_URL` | Optional public edge gateway for hosted frontend streaming |
| `MAFUTANI_REFERRAL_COMMISSION_MFT` | MFT commission per referred signup (default 10) |
| `CHAIN_API_URL` | HTTPS URL of the Python CommCoin service |
| `CHAIN_API_TOKEN` | Shared token for the chain service, if configured |

Set them with:

```bash
netlify env:set NAME 'value' --context production --scope functions --force
```

## 2. Live MetaTrader 5

MT5 requires a Windows host running the terminal; it cannot be embedded in
Netlify.

1. On the Windows host, start the bridge:
   ```bash
   python services/mt5/bridge_server.py --port 8031 --token <TOKEN>
   ```
2. Attach `services/mt5/MafutaniBridge.mq5` to a chart in the terminal.
3. Expose the bridge over HTTPS (Cloudflare Tunnel, Tailscale Funnel, or a
   reverse proxy with TLS). Do not expose plain HTTP to the internet.
4. Set `MT5_BRIDGE_URL` and `MT5_BRIDGE_TOKEN` in Netlify and redeploy.
5. Verify: `GET /api/live/config` should return `available: true` for Pro,
   Institutional and Admin tiers.

Live orders require `confirm:true` and are audited. MT5 `retcode 10009` is
acceptance, not a fill; the UI reports `open` until the EA reports a fill.

## 3. CommCoin / MFT and M-Pesa

The chain lives in the Python service (`app.py`, `chain/`, `minting/`), not in
the TypeScript Netlify port. The Netlify app proxies every `/api/chain/*` and
`/api/offramp/mpesa*` request to `CHAIN_API_URL`.

1. Deploy the Python service to a host that supports long-lived processes
   (Render, Railway, Fly.io, or a VPS) using the repository `Dockerfile`.
2. Persist `chain/mft.db` and wallet/seed state on a volume. Never commit them.
3. Set `CHAIN_API_URL` to the public HTTPS origin and `CHAIN_API_TOKEN` to a
   shared secret.
4. Redeploy Netlify. `/api/status` will continue to report the chain as
   unconfigured until the variable is present.

Until this is done the CommCoin page shows an explicit 503 with the missing
configuration. It never fabricates chain data.

## 4. Market data refresh

Daily history is fetched from Yahoo Finance and written to `candles_1d`:

```bash
node scripts/seed_neon_market.mjs
```

Run it on a schedule (daily after the US close) from CI or a cron host. The
script is idempotent: it upserts bars and the latest quote per symbol.

## 5. Verification checklist

```bash
curl -s https://<site>/api/status
curl -s -X POST https://<site>/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"<admin>","password":"<password>"}'
```

Then, with the returned session token:

```bash
curl -s https://<site>/api/portfolio -H "X-Session: <token>"
curl -s https://<site>/api/screener -H "X-Session: <token>"
curl -s https://<site>/api/live/config -H "X-Session: <token>"
```

Expected: `status.ok = true`; portfolio returns cash/positions/summary;
screener returns stored instruments; live config reports `available` only when
the MT5 bridge is configured.

## 6. Trading-mode policy

- Local development (`app.py`, Raspberry Pi node) is **paper**. `.env.local` sets
  `TRADING_MODE=paper`.
- Hosted Netlify is **live-only**. Paper order entry returns HTTP 403. Set
  `TRADING_MODE=live` in Netlify (default when unset).
- Live orders additionally require `MT5_BRIDGE_URL` + `MT5_BRIDGE_TOKEN`, a tier
  with `live_enabled`, and `confirm:true`.

## 7. Operator textbook

`docs/Mafutani_Textbook.pdf` (also served at `/Mafutani_Textbook.pdf`) covers
architecture, page-by-page operations, risk, chain operations, security,
investor reporting, the CBK DhowCSD/bond blueprint, and the zero-dependency
broker adapter blueprint.

## 8. Live venue routing (Option B: Alpaca + MT5)

Hosted live orders route by instrument:

| Instrument | Venue | Environment |
| --- | --- | --- |
| US equities (AAPL, MSFT, NVDA, ...) | Alpaca | `ALPACA_API_KEY`, `ALPACA_API_SECRET` |
| Crypto (BTCUSD, ETHUSD, SOLUSD, XRPUSD) | Alpaca | same keys |
| FX, metals, energy, indices | MT5 | `MT5_BRIDGE_URL`, `MT5_BRIDGE_TOKEN` |

Alpaca base URL defaults to `https://api.alpaca.markets` (live) and must be
HTTPS. Set `ALPACA_BASE_URL` only to point at a different live host. The adapter
maps `BTCUSD` -> `BTC/USD` and submits market/limit orders; fills are taken from
Alpaca's order response.

Instruments with no adapter (non-US indices, futures such as US10Y, and
commodities when MT5 is absent) are rejected with an explicit venue error. They
are never routed to a simulated venue.

## 9. Journal and reconciliation

Every order path writes a `journal` row with `kind='trade'` and
`ref_id='order:<id>'`; backtests, AI reviews, and anomaly reviews are logged too.
Admin -> Trade ledger shows all users, and `/api/admin/journal` returns a
reconciliation count of orders missing a journal row. Backfill was run for
existing orders and backtests.

## 10. Block reward (hard fork)

From `MAFUTANI_BLOCK_REWARD_FORK_HEIGHT` (default **4**), each block carries one
`block_reward` transaction:

- 500 MFT per block, halving every 1,000,000 blocks, capped at 10 halvings.
- No inputs; exactly one output to the miner address; creation epoch = block epoch.
- Exactly one reward tx per block. Zero before the fork height.
- The epoch seed (100B per 182 days) is unchanged and separate.

This is a hard fork. Every node must upgrade before mining a block at or above
the fork height. Old nodes reject the reward transaction. Existing blocks are
unchanged; height 4 was mined and credited 500 MFT to the Pi operator wallet.

## 11. CommCoin hosted bridge (current deployment)

The Pi chain is proxied through a Cloudflare quick tunnel for evaluation:

- `CHAIN_API_URL` points at the tunnel origin
- `CHAIN_API_TOKEN` matches `MAFUTANI_CHAIN_SERVICE_TOKEN` in
  `~/.config/systemd/user/mafutani.service`
- The Python chain accepts `X-Mafutani-Token` + `X-Mafutani-User` on
  `/api/chain/*` only, creates a chain identity for the hosted email, and skips
  CSRF for that signed proxy path.

Quick tunnels are **not durable**: the hostname changes when cloudflared
restarts. For production, use a named Cloudflare tunnel on a stable hostname,
or deploy the Python service with TLS on Render/Railway/Fly and update
`CHAIN_API_URL`.

Verified through the hosted site: chain info 200, wallet creation, and a mined
block at height 5 credited 500 MFT to the hosted user's chain wallet.

## 12. Order approvals and 3/3 consensus

Hosted live orders are requests, not executions.

- `POST /api/orders` creates `status='pending_approval'` and a
  `kind='trade_request'` journal row.
- Normal order: one admin approval.
- Large move: `ORDER_CONSENSUS_THRESHOLD` (default 100000 notional) requires
  every active admin. With three admins that is 3/3.
- Approval rows live in `order_approvals`, unique per `(order_id, admin_user_id)`.
- Threshold met -> venue adapter executes. Venue failure -> `execution_failed`
  with Retry. Rejection closes the request. No paper fallback.

Endpoints: `GET /api/admin/orders/pending`,
`POST /api/admin/orders/:id/{approve|reject|retry}`.

## 13. Cash and M-Pesa C2C

- Default destination: `+254713270444` (`MPESA_C2C_NUMBER`).
- Deposits create `cash_movements` with `status='pending'`.
- Admin confirms receipt against the M-Pesa statement; confirmation credits
  `accounts.cash` once in a single statement (status + credit), so replays
  cannot double-credit.
- Rejection closes the movement with a note.
- `GET /api/admin/cash/reconcile` reports confirmed deposits, withdrawals,
  pending count/amount and account cash.
- M-Pesa is the funding rail, not the execution venue. KYC/AML, sanctions,
  tax and licensing remain operator responsibilities.
