# Mafutani Documentation

> **Mafutani** is a zero-dependency, stdlib-only Python platform for experimental trading, **CommCoin/MFT (PiNet)**, edge tick streaming & AI, and operator-guarded off-ramps.

## Current Stance

- **Stdlib-only runtime** (enforced by `tests/test_zero_dependency.py`). No npm build for the core app. The third-party edge stack (`edge/`, `services/`) is deployment-time only and exempted like `services/`.
- **Trading:** paper default; live paths gated/audited. Live execution routes through the open-source **NautilusTrader** worker; the MetaTrader 5 bridge is deprecated (opt-in only). Not financial advice.
- **Tick streaming:** deterministic tick-by-tick pipeline (`ticks/`) with ring buffers, fan-out, WebSocket/SSE gateway, hot stores (QuestDB ILP / rolling SQLite) and batched 1m-candle checkpoints into Neon. Offline simulator/replay works with zero API keys.
- **Edge AI:** Hailo-10H sidecar scores microstructure/sentiment asynchronously with graceful CPU fallback; NPU state never blocks tick delivery or execution.
- **CommCoin/MFT:** experimental, unaudited chain (SHAKE256 PoW, hash-based PQC WOTS+/Merkle, 182-day epochs, **100B MFT** deterministic seed, token expiry/replacement, Merkle proofs, PiNet SBC capture/sync). `$100,000/CommCoin` is **reference/config metadata only** — not a market price or guarantee.
- **PiNet cluster:** SBC-first, cross-device share mining with a transparent machine reward ladder (Pi + AI hat > Pi + SSD > hatless Pi >> GPU mini-PC/Mac), one-command onboarding via invite tokens (own Tailscale or HTTPS), per-member bearer tokens — incentive policy, not consensus security.
- **Off-ramps:** CommCoin → M-Pesa (Daraja) user/admin flows when operator-configured; **acceptance ≠ settlement**. Zero-dep KYC hooks are workflow plumbing, not legal compliance.
- **Securities & accounting (Kenya):** CDSC-style T+2 workflow, NSE reference data, T-bill/bond pricing, double-entry ledger with invoices/receipts — workflow plumbing, **not a CMA brokerage licence**.
- **Referrals:** every tier can invite; operator-configured MFT commissions recorded as ledger entries, settled through the ordinary wallet path.
- **Security/remediations:** explicit `confirm` gates, PQC state save fail-safes, reference-only labeling, and off-ramp settlement disclaimers reduce preventable risk; **residual risk remains** (unaudited, irreversible/key loss, no guarantees, third-party settlement/compliance). See [Policies](POLICIES.md) and [SECURITY.md](../SECURITY.md).

## Read First

| Doc | Purpose |
|---|---|
| [../README.md](../README.md) | Quick start, config, API overview, project layout |
| [POLICIES.md](POLICIES.md) | Risk, payments/KYC, security controls & residual risks |
| [MAFUTANI_CHAIN.md](MAFUTANI_CHAIN.md) | Chain, PQC, Merkle, PiNet, cluster, compositor, off-ramp/KYC APIs |
| [EDGE_PI5_PIZERO_RUNBOOK.md](EDGE_PI5_PIZERO_RUNBOOK.md) | Pi 5 + Hailo-10H, Pi Zero cluster, own-Tailscale onboarding, Netlify/Neon preservation |
| [EDGE_TICK_STREAM_PLAN.md](EDGE_TICK_STREAM_PLAN.md) | Architecture, cloud-compatibility audit & purge plan |
| [STREAMING_GUIDE.md](STREAMING_GUIDE.md) | Live tick stream operations: transports, latency, provenance, long memory, node recovery |
| [INVESTOR_LAB.md](INVESTOR_LAB.md) | The Investor Lab on both edge devices (Pi 5 + pinet-alpha): components, access, sync, lab rules |
| [TROUBLESHOOTING.md](TROUBLESHOOTING.md) | Symptom → cause → fix: login loops, stale UI, degraded stream, empty charts, rate limits, node recovery |
| [HARDWARE_REWARD_LADDER.md](HARDWARE_REWARD_LADDER.md) | Which machine configs lead to the highest block-reward capture weights (Pi + AI hat > Pi + SSD > hatless Pi ≫ GPU rigs) |
| [../SECURITY.md](../SECURITY.md) | Vulnerability reporting & sensitive areas |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Contribution workflow & quality checklist |
| [../CHANGELOG.md](../CHANGELOG.md) | Notable changes |

## Design Records

- [RFCs](rfcs/) and [../rfcs](../rfcs/) (mirrored copies may exist)
- [RFFs](rffs/) and [../rffs](../rffs/)
- [Research: Sub-agent trading](research-subagent-trading.md)
- [MAFUTANI_RFC_RFF_SUMMARY.md](../MAFUTANI_RFC_RFF_SUMMARY.md)

## Quick Start

```bash
python3 scripts/seed.py
python3 app.py
# SBC/local: PORT=8000 MAFUTANI_NO_FEED=1 MAFUTANI_PINET_ROUNDS=100000 python3 app.py
# Tick engine: MAFUTANI_TICKS_ENABLED=1 python3 app.py   (deterministic simulator, zero keys)
```

## UI Areas

Markets, Chain (`#/chain`), Desktop (`#/desktop`), Wallet, Policies (`#/policies`), plus trading/admin views depending on role/config. The telemetry bar shows stream mode/throughput/latency, engine, NPU and PiNet miner status; the Investor page ships the operator textbook (PDF, rebuilt by `scripts/build_textbook.py`).

## GitHub Pages

Published via GitHub Pages workflows when configured (workflow files may require a token with `workflow` scope to push). See repository Actions/settings.
