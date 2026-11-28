# Mafutani Edge Tick-Streaming Overhaul — Architecture, Cloud Compatibility & Purge Plan

> Phase 1 deliverable of the sovereign tick-streaming, edge-AI & micro-block overhaul.
> Every claim below was verified against the repository at the time of writing; no file paths,
> symbols, schemas or dependencies are guessed. See also `docs/EDGE_PI5_PIZERO_RUNBOOK.md`
> (delivered in Phase 7) for deployment instructions.

## 1. What the repository actually is (verified)

| Layer | Verified reality |
|---|---|
| Python runtime | **stdlib-only** (enforced app-wide by `tests/test_zero_dependency.py`; sweeps `core, data, api, engines, brokers, scripts, minting, chain, node, compositor` + `app.py`; `services/` is the only exempted separately-run tree). No `requirements.txt` anywhere. |
| Main server | `app.py` — `http.server` + SQLite (`data/trading.db`), SSE `/stream/quotes` (5s poll of `quotes_l1`), background feed loop every 30s (`_feed_once`: Coinbase/Kraken REST top-of-book via `data/feeds.py`, synthetic fallback). |
| Feed pipeline | `data/feeds.py` — `CryptoPoller`, `VenuePoller`, `synthetic_tick`, `persist_venue_quotes`, prune/retention. `engines/dataprov.py`, `data/cot.py`, `data/fred.py`, `data/news.py` (Yahoo RSS headlines) are the other data sources. |
| Brokers | `brokers/` — `paper.py` (default), `rest.py` (venue profiles), `mt5.py` (MQL5 EA bridge over stdlib HTTP), `registry.py` (name → factory), `interactive.py`/`agent.py` (BrokerSession), `vibe.py`/`godmode.py`/`gods.py` (guardrails). Live gating: `LIVE_TRADING_ENABLED`, tier `live_enabled`, `confirm:true`, risk engine. |
| MT5 surface | `brokers/mt5.py`, `services/mt5/bridge_server.py` + EA source, `scripts/build_mt5_ea.py`, `scripts/mt5_preflight.py`, `netlify/functions/lib/mt5.ts`, `netlify/functions/lib/trading.ts` + `venues.ts` (Alpaca → MT5 live chain), tests `test_mt5_bridge.py`, `test_mt5_mql5_parser.py`, `test_mt5_preflight.py`, `test_build_mt5_ea.py`, UI strings in `web/app.js`/`web/index.html`, docs. |
| Bloomberg | **No Bloomberg integration exists.** Only the terminal UI description ("Bloomberg-style terminal") in README/docs. Nothing to purge beyond wording; UI keeps its layout. |
| Yahoo | `scripts/fetch_yahoo.py`, `scripts/fetch_yahoo_intraday.py` (daily/intraday backfill), `engines/dataprov.py` (source list), `data/news.py` (RSS headlines), `netlify/functions/lib/schema.ts` (default source string), `netlify/functions/lib/wiki.ts` (doc string), `core/asof.py` (as-of guards), tests `test_fetch_yahoo.py`, `test_api_candles_tf.py`. |
| Netlify | `netlify.toml` (publish `web/`, `npm run build` = `tsc --noEmit`, functions dir `netlify/functions`, edge function `rate-limit`, SPA fallback redirect, security headers/CSP). `netlify/functions/api.ts` + `lib/*` (TS port on **Neon Postgres** via `@neondatabase/serverless` — `lib/db.ts`). |
| Neon | `.env.local` (`DATABASE_URL`, `DATABASE_URL_UNPOOLED`, `NEON_REALTIME_URL`, Neon S3 buckets, `NEON_AI_GATEWAY_*`), `neon.ts` (Neon config: realtime, auth, aiGateway, buckets, branch TTLs), `.github/workflows/neon-branch.yml` (branch-per-PR). **Neon is touched only by the TS port.** |
| Frontend | Vanilla JS SPA: `web/app.js` (state store, 10s poll of `/api/quotes` — works identically on Python and Netlify), `web/terminal.js` (OpenTerminal), `web/palette.js` (Ctrl+K), `web/charts.js` (canvas), `web/i18n.js`, `web/wallet.js`, `web/index.html` (status bar `<div id="sb">`, locale select already lists EN/SW/FR/ES/AR/PT/DE/ZH/HI). |
| i18n | `core/i18n.py` (`SUPPORTED = en, sw, fr, es, ar, pt, de, zh, hi`), catalogs `data/locales/{en,sw,fr,es,ar}.json` — **pt, de, zh, hi catalogs are missing** (fall back to `en`). |
| Edge/deploy | `deploy/docker-compose.yml` (app + traefik + prometheus + grafana), `deploy/mafutani.service`, `Dockerfile`. `chain/miner.py` + `node/pinet.py` = existing CommCoin SBC capture (bounded rounds, `MAFUTANI_PINET_ROUNDS`). |
| Tests/CI | 75+ test files, ~1880 tests (`python3 -m pytest`, baseline green: 5/5 zero-dep, `npm run build` clean, tree clean at HEAD `3decdae`). |

## 2. Non-negotiables — how each is honoured

1. **Zero MT5 / Zero Bloomberg** → MT5 is **deprecated**: kept on disk for legacy operators but gated behind `MAFUTANI_ALLOW_DEPRECATED_MT5=1` (registry refuses otherwise), removed from the active live-routing chain, marked DEPRECATED in UI/venue registry/docs. Bloomberg: nothing to remove; wording only.
2. **Netlify workflow preserved** → no change to `netlify.toml` except an additive `wss:` entry in `connect-src` (required for WebSocket streaming; every other directive byte-identical). TS additions are new modules; existing `api.ts`/`db.ts`/Neon patterns untouched. `npm run build` stays green.
3. **Neon preserved** → Neon remains the relational store of the TS port. Raw ticks **never** hit Neon. The edge node aggregates ticks into 1m candles and POSTs **batched checkpoints** to a new, additive `/api/stream/checkpoints` route in `netlify/functions/api.ts` (operator-token gated, same `db()` pool + `candles_1m` upsert pattern as existing code). Self-hosted Python gets the same endpoint writing its own SQLite `candles_1m`.
4. **stdlib-only discipline** → the whole tick core is a new swept package `ticks/` (pure stdlib, including a minimal WebSocket client/server frame codec over `socket`/`ssl`). Third-party edge services (FastAPI gateway, NautilusTrader, HailoRT, Timescale) live in a new `edge/` tree exempted from the sweep exactly like `services/` today, with an explicit justification recorded in the sweep test.
5. **Pi 5 + Hailo-10H** → CPU workers: tick ingestion (ring buffers), fan-out, QuestDB ILP writes, NautilusTrader order routing. NPU: asynchronous `edge/hailo` sidecar consuming rolling windows off the internal bus; graceful `CPU FALLBACK` when `/dev/hailo0` is absent (dev/CI/Netlify).
6. **Pi Zero micro-block** → `edge/microblock` stdlib-only worker; opt-in (`MAFUTANI_MICROBLOCK_ENABLED=1`), default-off, isolated from NautilusTrader, max-difficulty guardrails, CPU duty-cycle cap ≤ 80%, thermal monitoring, telemetry over the Mafutani bus.
7. **Zero cloud AI lock-in** → all sentiment/anomaly scoring runs locally (pure-Python scoring core in `ticks/signals.py`; optional Hailo HEF acceleration). No paid LLM API is ever required.

## 3. What gets added (summary)

| Piece | Location | Notes |
|---|---|---|
| Tick schema, ring buffers, seq/gap tracking | `ticks/schema.py`, `ticks/ring.py` | canonical `symbol, venue, bid, ask, last, volume, sequence, exchange_ts_ns, ingest_ts_ns` |
| Deterministic tick simulator + JSONL/CSV replay | `ticks/sim.py`, `ticks/replay.py` | seeded; offline end-to-end streaming/backtest/paper on day one |
| Pluggable sources incl. WebSocket feeds | `ticks/sources.py`, `ticks/wsproto.py` | stdlib WS client (Kraken/Finnhub-style public feeds), HTTP poll, sim, replay |
| Hot store adapters | `ticks/store.py` | `sqlite` (default, rolling), `questdb` (ILP/HTTP batched async), `null`; Timescale adapter in `edge/` |
| Neon checkpoint sync | `ticks/store.py` + `netlify/functions/api.ts` + `api/routes.py` | aggregated 1m candles, batched POST, operator token |
| Fan-out hub + backpressure | `ticks/hub.py` | per-subscriber bounded queues, drop/coalesce policy, gap detection, metrics |
| Stream gateway (WS + SSE) | `ticks/gateway.py` + `app.py` hooks | `/ws/ticks`, `/stream/ticks`, `/api/stream/status`, `/api/stream/replay` |
| Execution engine adapter (NautilusTrader) | `brokers/nautilus.py`, `services/nautilus/` | open-source replacement; strict paper/live separation, confirm gates |
| MT5 deprecation | `brokers/mt5.py`, `brokers/registry.py`, `netlify/functions/lib/{mt5,venues,trading}.ts`, UI strings | opt-in only via env flag |
| Edge intelligence | `ticks/signals.py`, `ticks/npu.py`, `edge/hailo/` | microstructure/regime scoring, local sentiment tagging, NPU status |
| Micro-block worker | `edge/microblock/`, `ticks/microblock.py` | Pi Zero worker + control plane surfaced to OpenTerminal |
| Frontend HF rendering | `web/tickstream.js`, `web/app.js`, `web/index.html`, `web/terminal.js`, `web/palette.js`, `web/charts.js` | rAF batching, ring-buffered series, telemetry status bar, graceful DEGRADED mode on Netlify |
| i18n | `data/locales/{en,sw,fr,pt,de,zh,hi}.json` (+es, ar untouched) | stream/npu/engine/microblock keys in all 7 required languages |
| Docs & config | `docs/EDGE_PI5_PIZERO_RUNBOOK.md`, `.env.example` (new), `docs/EDGE_TICK_STREAM_PLAN.md` (this file) | full runbook incl. Netlify/Neon preservation |

## 4. Purge / deprecation inventory

| Target | Action | Verification |
|---|---|---|
| `brokers/mt5.py` | Keep; `build()` refuses unless `MAFUTANI_ALLOW_DEPRECATED_MT5=1`; docstring DEPRECATED banner | existing MT5 adapter tests still pass (direct construction); new deprecation tests |
| `brokers/registry.py` | `describe("mt5")` gains `deprecated: true`; `get_broker("mt5")` refuses without opt-in env | `test_brokers.py` updated |
| `services/mt5/*` | Keep (legacy migration path); README DEPRECATED banner | untouched tests |
| `scripts/build_mt5_ea.py`, `scripts/mt5_preflight.py` | Keep; header DEPRECATED note | untouched tests |
| `netlify/functions/lib/mt5.ts` | Keep; export `deprecated = true`; `venues.ts` flags it; routing order Alpaca → **Nautilus** → MT5 (last, opt-in) | `tsc --noEmit` |
| `web/app.js`, `web/index.html` MT5 strings | Reword: MT5 → "deprecated (legacy)" / Nautilus | grep audit |
| Yahoo polling scripts | Keep as legacy daily backfill; DEPRECATED headers; tick-replay path replaces delayed polling for streaming use | existing Yahoo tests pass |
| `data/news.py` Yahoo RSS | Keep (headline ingest, not price polling); sentiment now scored locally | `test_news.py` |
| Bloomberg wording | README/docs say "terminal-style" (no data dependency existed) | grep audit |

## 5. Execution order

1. **Phase 2** — `ticks/` core + tests (schema/ring/sim/replay/sources/wsproto/store/hub/agg), sweep-test update.
2. **Phase 2b** — gateway + `app.py` wiring (`/ws/ticks`, `/stream/ticks`, `/api/stream/*`), checkpoint endpoint in `api/routes.py` and `netlify/functions/api.ts`.
3. **Phase 3** — `brokers/nautilus.py` + `services/nautilus/` + registry wiring + MT5 deprecation (Python and TS) + UI string updates.
4. **Phase 4** — `ticks/signals.py`, `ticks/npu.py`, `edge/hailo/`.
5. **Phase 5** — `edge/microblock/`, `ticks/microblock.py`.
6. **Phase 6** — frontend (`tickstream.js`, status bar, charts batching), terminal commands, palette actions, i18n ×7.
7. **Phase 7** — full test suite + `npm run build` + `node --check` on JS, runbook, `.env.example`, README updates.
