# Tick-by-Tick Streaming Guide

How the sovereign tick stream works end to end: edge nodes ingest,
the hub fans out, clients degrade honestly, long memory tiers, and the
hard-won operational lessons (latency, provenance, offline behavior).

---

## 1. Architecture

```
Coinbase Exchange (public ws-feed, no keys)
        │  ticker + matches channels, 15 USD/USDT pairs
        ▼
Edge node (Pi 5 / pinet-alpha) ── ticks/engine.py ──▶ TickHub (per-symbol
   • MicrostructureScorer                           subscriber rings)
   • CandleAggregator (closed 1m bars)                    │
   • LocalCandleStore ──▶ candles_1m ─┐                    │  WS /ws/ticks
     └─ rollup ──▶ candles_1h ─────────┤ long memory        │  SSE /sse/ticks
                    candles_1d ◀────────┘ (1..30y)          │  status /api/stream/status
                                                           ▼
                                    Browsers: WS ─▶ SSE ─▶ /api/quotes polling
                                    (honest DEGRADED when the node is down)
```

- **Source**: `MAFUTANI_TICKS_SOURCE=coinbase` (default `sim` is the
  deterministic simulator — never used in production).
- **Symbols**: `MAFUTANI_TICKS_SYMBOLS` — routed through
  `data/cryptomarkets.ROUTES`; symbols without a real route are excluded
  from the live feed.
- **Hot store**: `MAFUTANI_TICKS_STORE=sqlite` (`data/ticks.db`, rolling).
- **Neon checkpoint** (optional): `MAFUTANI_CHECKPOINT_URL` pushes
  aggregated 1m candles via token-gated `/api/stream/checkpoints`.

## 2. Latency (root cause fixed: 45,000ms → ~100ms)

The WebSocket source originally filled a **256-tick batch before
returning** — at ~14 t/s that is ~18 seconds of buffering, so every
tick arrived seconds stale. `ticks/sources.py` now enforces
`BATCH_WINDOW_S = 0.1`: a read cycle returns within 100 ms regardless
of batch fill.

- Hub latency is recorded **once per tick** (not per subscriber).
- The client status bar prefers the server-measured `hub.avg_latency_ms`
  (clock-skew-free). The client-side fallback corrects browser↔node
  clock offset from status frames.
- Keep nodes NTP-synced (`sudo timedatectl set-ntp true`); the offset
  correction masks skew but does not fix it.

## 3. Provenance: no simulated data in user operation

Every tick/bar carries `source` (`coinbase`, `ticks`, `synthetic`, …).
When a node runs a real source (`MAFUTANI_TICKS_ENABLED=1` + a non-sim
source), `/api/quotes`, `/api/screener` and `/api/universe` **exclude
synthetic books** unless `MAFUTANI_ALLOW_SYNTHETIC_QUOTES=1`. The
chart, Analysis mini-chart and Scalp Live read `/api/history` (real
tiered bars) rather than the synthetic candle tables.

## 4. Long memory: 1y … 30y back, 30y forward

Closed 1m bars roll up into `candles_1h` and `candles_1d`
(`ticks/history.py`), retention configurable:

| Tier | Env | Default |
|---|---|---|
| 1m | `MAFUTANI_HISTORY_1M_YEARS` | 2 |
| 1h | `MAFUTANI_HISTORY_1H_YEARS` | 10 |
| 1d | `MAFUTANI_HISTORY_1D_YEARS` | 40 |

- `GET /api/history?symbol=BTCUSD&years=30&tf=auto|1m|1h|1d&limit=N`
  — `tf=auto` picks the coarsest tier that still covers the horizon.
- `GET /api/inference/longterm?symbol=X&horizon_years=30&years_back=30`
  — block-bootstrap Monte Carlo with GARCH-lite vol clustering.
  **Inference, not a forecast**; refused below 1 year of real daily
  history. Deterministic per `seed`.
- Netlify proxies both endpoints to `CHAIN_API_URL` (the edge), so the
  hosted UI and the tailnet UI serve identical data.

## 5. Client behavior (web/tickstream.js)

1. Probe `/api/stream/status` (authoritative; also delivers the
   operator's `edge_stream_url` for hosted frontends).
2. Connect WS → on failure, SSE → on failure, `/api/quotes` polling
   with **STREAM DEGRADED** and a 5 s re-upgrade attempt.
3. `STREAM CONNECTING` is the honest initial state; the bar is never
   blank. The stream status card shows `NAUTILUS`/`NPU`/`PIZERO`
   telemetry from the same status call.

No symbol is hardcoded anywhere: pages ask for one until the operator
explicitly types/selects it (`mafutani_chosen_symbol`), and rendered
defaults are never auto-persisted.

## 6. Node operations

### Edge unit (Pi 5)
```bash
sudo systemctl restart mafutani-edge     # app + stream
sudo systemctl restart mafutani-hailo-sidecar
sudo systemctl restart mafutani-microblock
sudo tailscale serve --bg 8000           # HTTPS/wss over the tailnet
```

### pinet-alpha
```bash
systemctl --user restart mafutani        # repo working tree, live feed
```

### Deploy flow
```bash
# from the repo host (pinet-alpha)
rsync -az --exclude '*.db' --exclude 'data/wallets/' --exclude '.git/' \
  ./ administrator@<pi>:/home/administrator/mafutani/
ssh administrator@<pi> 'echo <pw> | sudo -S systemctl restart mafutani-edge'
```

Both units run `Restart=on-failure` and are enabled for boot: a node is
**unavailable until it is online again** (the stream status reports
offline truthfully; the hosted chart shows nothing rather than stale
or synthetic data when the edge is down).

### Network changes (happened 2026-11-29, twice)
A router change moved pinet-alpha from wired `172.19.74.0/24` to WiFi
`192.168.8.0/24`; the Pi stayed on the old LAN and dropped off the
tailnet for ~15 min, then came back on a third subnet (`10.20.237.x`).
Lesson: **always address the Pi by its tailnet identity**
(`administrator@mafutani-pi5`, or the `100.x` tailnet IP from
`tailscale status`) — never a LAN address, which changes with the
router. Recovery checklist: `ip addr` / `nmcli dev status` on the node,
confirm `tailscale status` shows it, and remember tailscaled
reconnects automatically once networking is back.
