# Changelog

All notable changes to this repository should be documented here.

The format is inspired by [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Dates use `YYYY-MM-DD`. This project is experimental; versions/tags may be
added when release discipline is established.

## [Unreleased]

### Added — Sovereign tick streaming, edge AI & PiNet cluster (2026-11-28)
- **`ticks/` core (stdlib, swept by the zero-dependency test):** canonical Tick Event Schema (`symbol, venue, bid, ask, last, volume, sequence, exchange_ts_ns, ingest_ts_ns`), bounded ring buffers with coalescing, deterministic tick simulator + JSONL replay (zero API keys, offline end-to-end), sequence gap/dup/reset tracking, fan-out hub with per-subscriber backpressure (drop/coalesce) and latency/throughput metrics, tick→1m candle aggregation, hot stores (rolling SQLite, QuestDB ILP over HTTP, null) with batched async writers, and a Neon candle-checkpoint pusher (aggregated checkpoints only — raw ticks never touch Neon).
- **Stream gateway:** stdlib RFC 6455 WebSocket codec + client (`ticks/wsproto.py`); `/ws/ticks` (subscribe/unsubscribe) and `/stream/ticks` (SSE) in `app.py`; `/api/stream/status`, `/api/stream/replay`; Netlify twin `/api/stream/status` + token-gated `/api/stream/checkpoints` (upserts via the existing Neon pool, `candles_1m` `UNIQUE(symbol,ts)`); CSP `connect-src` gains `ws: wss:` in both `app.py` and `netlify.toml`.
- **NautilusTrader execution path (open-source MT5 replacement):** `brokers/nautilus.py` adapter (acceptance≠fill, confirm/tier/live gates, 504 reconcile) + isolated headless worker `services/nautilus/` + `netlify/functions/lib/nautilus.ts`; live routing is now Alpaca → Nautilus → MT5. **The MT5 bridge is deprecated:** refused unless `MAFUTANI_ALLOW_DEPRECATED_MT5=1` (Python) / `MT5_BRIDGE_URL` still set (Netlify), flagged `deprecated` in registry/venue listings and docs.
- **Hailo-10H edge intelligence:** `ticks/npu.py` status abstraction (`NPU: HAILO-10H ONLINE` / `WORKER OFFLINE` / `CPU FALLBACK`), `ticks/signals.py` (microstructure blowout/tick-velocity/vol-regime scoring + local lexicon sentiment — zero cloud AI lock-in), `edge/hailo/worker.py` sidecar with heartbeat file and CPU fallback by design.
- **PiNet cluster (SBC-first, cross-device micro-block mining):** `chain/shares.py` (low-difficulty shares over the existing SHAKE256 PoW, clamped difficulty guardrails, server-side verification, block-grade shares submitted via the ordinary Miner path), `node/attestation.py` (device-class fingerprint: sbc/mobile/tablet/desktop), `node/cluster.py` (members, jobs, verified share ledger, capture-credit weighting — sbc 1.0 · mobile/tablet 0.6 · desktop 0.4, ×1.5 cluster multiplier, duty/thermal violators weighted 0; incentive policy, NOT consensus security), `ticks/microblock.py` control plane, `edge/microblock/worker.py` (Pi Zero, stdlib-only, ≤80% duty cap, thermal caps), browser mining via `web/shake256.js` (pure-JS SHAKE-256, FIPS-202 self-test, verified against hashlib) + `web/microminer.js` (Web Worker, duty-capped, server-verified shares). All off by default; strictly isolated from live execution.
- **Frontend high-frequency rendering:** `web/tickstream.js` (WebSocket with SSE fallback, rAF batching, per-symbol ring buffers, LIVE/REPLAY/DEGRADED/OFFLINE telemetry bar: ticks/sec, latency, engine, NPU, PIZERO status); every page's `startSSE` now consumes live ticks transparently and degrades to `/api/quotes` polling on hosted builds.
- **OpenTerminal & palette commands:** `stream status|replay`, `sub/unsub`, `npu status`, `engine status`, `microblock status|start|stop`, `cluster status`, `attest status`, `sec status`, `cds accounts|orders`, `tbill`, `bond price|ytm`, `invoice`, `receipt`, `trial`, `ledger`; Ctrl+K quick actions for all of them; i18n keys in EN/SW/FR/PT/DE/ZH/HI (+ES/AR) incl. new `pt/de/zh/hi` catalogs.
- **`securities/` package (Kenyan capital-markets workflow plumbing):** `cdsc.py` (CDS accounts, T+2 settlement state machine, order lifecycle, corporate actions), `nse.py` reference catalogue, `treasury.py` (T-bill true-yield/discount pricing, bond pricing/YTM, auction book), `accounting.py` (double-entry ledger, invoices/receipts/statements, numbered documents), `skill.py` (beginner→CPA view tiers 1–5), `documents.py` renderers; `/api/securities/*` routes. Explicitly NOT a CMA brokerage licence / settlement / tax advice.
- **Edge deploy stack:** `edge/` (FastAPI gateway, Hailo sidecar, micro-block worker, systemd units, ARM64 docker-compose for QuestDB + Nautilus worker), `docs/EDGE_PI5_PIZERO_RUNBOOK.md`, `docs/EDGE_TICK_STREAM_PLAN.md`, `.env.example`.
- **Own-Tailscale cluster onboarding:** one-time invite tokens (hash-stored, rate-limited redeem) → per-member bearer tokens (`X-Member-Id`/`X-Member-Token`, revocable, constant-time compared); `scripts/cluster_onboard.sh` (one command: worker download + redeem + systemd unit; served at `/cluster_onboard.sh`); worker endpoints accept member tokens; runbook documents same-tailnet / node-share / public-HTTPS patterns.
- **Transparent machine reward ladder:** attestation now collects Hailo-hat presence, storage class, GPU and Apple-silicon signals; capture-credit weights follow an explicit ladder (Raspberry Pi + AI hat highest → GPU mini-PC/Mac mini meager-low, all env-tunable); published publicly at `GET /api/node/cluster/rewards`, in `cluster status`, and in the textbook.
- **Referral commissions in MFT (all tiers):** `core/referrals.py` + `netlify/functions/lib/referrals.ts`; signup accepts a referral code and records an operator-configured MFT commission (ledger entry, one per referee, self-referral refused, admin settlement through the ordinary wallet path); `GET /api/referrals/me`, admin list/settle, `referral` terminal command, i18n keys.
- **MFT faucet + unified earnings off-ramp:** `core/faucet.py` (operator-funded, rate-limited drops mined on-chain; off by default) with `/api/faucet{,/claim}` + admin wallet/claims + `faucet` terminal command; `minting/earnings.py` (wallet + referrals + linked-device capture credit + view-only paper P&L) surfaced in `/api/offramp/mpesa/info`; referral `pay_mft` settlement actually pays MFT via the treasury wallet.
- **Raspberry Pi stock data:** `scripts/fetch_rpi_stock.py` (LSE RPI.L daily bars from free sources, provenance-tagged); OpenInsider documented as no-API/no-scrape.
- **Acknowledgements & strategy docs:** `docs/ACKNOWLEDGEMENTS.md` (Raspberry Pi Foundation + AvNet R&D, formally thanked), `docs/COMMCOIN_KENYA.md` (Pi gold-rush / crypto-tourism strategy with honest limits).
- **Docs & textbook:** Investor textbook chapters 19–20 (edge streaming/Hailo/PiNet ladder; Kenyan securities/accounting/referrals), PDF rebuilt; README, index, MAFUTANI_CHAIN, POLICIES, PRODUCTION, HARDENING (controls H-15…H-20), VENUE_ADAPTER, netlify-port/ROUTES, SECURITY and HANDOFF updated.

### Security (hardening batch, from internal audit 2026-11-09; not a certification)
- `app.py`: static file serving now resolves symlinks via `realpath` and requires the resolved path to stay inside the web root; response `Content-Type` stripped of CR/LF (header-injection guard).
- `api/routes.py`: `_redirect` strips CR/LF from `Location` and all extra headers.
- `brokers/base.py`/`registry.py`: credential fingerprint keyed with HMAC-SHA-256 (was unsalted SHA-256).
- `core/i18n.py`: locale subtag validated as a bare 2-3 letter tag before it becomes a filename (path-traversal guard).
- `core/logsafe.py`: otpauth secret redaction rewritten as a linear scan (was a quadratic-backtracking regex).
- `data/cot.py`, `data/fred.py`: report/series ids validated against strict regexes before use in cache paths.
- `data/proxy.py`: TLS minimum pinned to TLSv1.2 for venue traffic.
- `netlify/functions/lib/news.ts`: `&amp;` decoded last to avoid double-decoding.
- `web/app.js`: router uses own-property lookup so hash-derived keys can't resolve to inherited `Function` properties.
- Test repairs: `scripts/build_textbook.py` (reportlab) exempted from the zero-dependency sweep as build-only tooling; macro-regime seed dates made relative to today; shared `positionRows` assertion updated for the deferred Dashboard render. `data/wallets/*.journal` gitignored (wallet state).

### Added (caveat delivery + land/record anchors; experimental/unaudited)
- **Caveat delivery surfaces:** explicit experimental/unaudited and “not hardened/certified for all industries or disciplines” warnings across startup banner, `README.md`, `SECURITY.md`, `docs/POLICIES.md`, `/api/policies`, admin readiness, chain/off-ramp/wallet responses, and web UI (policies/chain/desktop).
- **CPIP/external ref policy reinforcement:** report-only; **no safe auto-update/auto-apply** (intentionally excluded). Manual security review required. No replacement for audits/formal/threat modeling/adversarial/fuzz/fork-stall testing/vetted standardized PQC migration with versioned test vectors/operator controls.
- **Land/asset technical anchors (bounded):** optional `memo`/`record` metadata/anchor support for chain transfers (`record` included in canonical tx/sighash when present; bounded by `MAX_MEMO_BYTES`/`MAX_RECORD_BYTES`, env-configurable). Web chain send supports memo/record JSON with explicit confirmation. **Not legal title, not a registry, not proof of ownership/enforceability.** “Any size” is technically bounded (UTXOs, tx/block bounds, memo/record limits, wallet PQC signature capacity, token expiry). Current token expiry/UTXO semantics may be unsuitable for durable land/title.
- **Wallet/chain send robustness:** `build_transfer` accepts `amount_base` and large integer/string amounts (avoids float precision for large values) and optional `record`; `/api/chain/send` requires `confirm:true`, accepts memo/record, and returns explicit disclaimers.

### Changed
- Memo truncation removed in chain send API path (was 140 chars); memo/record are now validated/bounded by chain limits with clear errors. Existing txs without `record` remain compatible.

### Added (preventive controls; not guarantees/compliance)
- Off-ramp: `idempotency_key` support, velocity/cooldown/pending limits (env-configured), Daraja callback reconciliation scaffold (`POST /api/offramp/mpesa/callback`, admin callback list), maker-checker approve→submit hook (`MAFUTANI_OFFRAMP_MAKER_CHECKER`), step-up 2FA enforcement hook for sensitive admin actions (`MAFUTANI_REQUIRE_2FA_FOR_SENSITIVE`), admin readiness checklist (`GET /api/admin/readiness`).
- Wallet/PQC protocol safety (stdlib-only, experimental): sign on deep-copied key state, commit only after atomic save, best-effort append-only signing journal, fail-safe rollback in memory on save error; tx carries `pqc_safety` metadata.
- Docs: explicit CVE/CWE/implementation/state/fault-injection risk context for stateful HBS/WOTS+/XMSS components; no unsafe from-scratch PQC replacement.

### Added
- **CommCoin/MFT native integration** (stdlib-only): PiNet SBC block-capture node (`node/pinet.py`, `node/sync.py`), mempool/tx submit, chain export/import/headers, peer pull, and proof verification APIs.
- **Zero-dependency KYC workflow hooks** (`minting/kyc.py`): case status, hashed document references, admin review/audit events, and optional off-ramp gating (`MAFUTANI_KYC_REQUIRED_FOR_OFFRAMP`). Technical plumbing only — not legal/regulatory compliance.
- **CommCoin reference market symbols**: `MFTUSD`, `MFTKES` served as local/operator-configured reference quotes (`commcoin_reference`), clearly labeled — not external market liquidity/price guarantees.
- **User-facing CommCoin → M-Pesa (Daraja) off-ramp**: request APIs/UI, admin actions, CSRF/audit/explicit confirmation controls; acceptance is not settlement.
- **Merkle/proofs/compositor/node** capabilities surfaced and documented (experimental).
- Community/repo hygiene docs: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `LICENSE` (owner-defined status), `CHANGELOG.md`.

### Changed
- **Binance integration removed** (broker/feed/venue/scripts) and replaced with CommCoin/MFT-native/reference paths and neutral venue handling.
- **Minima integration removed**; funding stance is CommCoin/MFT + Daraja/operator-configured off-ramp controls.
- Documentation refreshed across README, policies, chain docs, RFC/RFF mirrors for current stance and honest risk/compliance posture.

### Security / Risk Notes
- CommCoin/MFT chain, PQC, PiNet sync/import, off-ramps, and admin controls are **experimental and unaudited**. No guarantees of value, stability, security, or compliance.
- `$100,000/CommCoin` is **reference/config metadata only** (`MAFUTANI_COIN_USD_VALUE`).
- Do not commit wallet seeds, `.env`, Daraja credentials, or local DBs.
