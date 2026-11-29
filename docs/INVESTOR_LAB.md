# Investor Lab on the Edge Devices

The **Investor Lab** is the sovereign research + trading environment that
runs identically on both edge devices: the Raspberry Pi 5 (`mafutani`)
and the mini-PC (`pinet-alpha`). Each device is a complete lab in one
box — live tick stream, paper trading, research (screener, scalp lab,
backtests, anomaly radar), long-memory history (1…30y), 30-year forward
inference, and the CommCoin/MFT chain.

## What runs on each device

| Component | Pi 5 (`mafutani`) | pinet-alpha |
|---|---|---|
| App + API (port 8000) | systemd `mafutani-edge` | systemd user `mafutani` |
| Live tick stream | Coinbase `ticker`+`matches`, 15 real pairs | same |
| Transports | WS `/ws/ticks`, SSE `/sse/ticks` | same (WS verified over Funnel) |
| Long memory | 1m→1h→1d tiers, `/api/history` 1…30y | same |
| 30y inference | `/api/inference/longterm` | same |
| CommCoin chain | local `chain/mft.db`, PQC wallet | same |
| Hailo-10H NPU sidecar | yes (`mafutani-hailo-sidecar`) | CPU fallback |
| Micro-block miner | yes (`mafutani-microblock`) | optional |
| Desktop | KDE plasma (X11), Terminator + opencode | desktop env |
| Remote desktop | **Raspberry Pi Connect** (rpi-connect, signed in) | ssh / tailscale |

## Access

| Device | Browser URL (tailnet) |
|---|---|
| Pi 5 | `https://mafutani-pi5.tail9f4a65.ts.net` (tailscale serve, HTTPS/wss) |
| pinet-alpha | `https://pinet-alpha.tail9f4a65.ts.net` (public Funnel) |
| Hosted | `https://mafutani.org` (Netlify; streams from the edge via `MAFUTANI_STREAM_URL`, chain/history/inference proxied via `CHAIN_API_URL`) |

Pi desktop access when not on-site: **Raspberry Pi Connect**
(`rpi-connect` v2.15.0, user service enabled at boot, linger enabled,
already signed in) — `connect.raspberrypi.com` in any browser.

## Same code, per-node data

All three surfaces (Pi, pinet-alpha, Netlify) run the same code from
`main`. Data is per-node by design: each edge device aggregates its own
ticks, tiers its own long memory, and runs its own chain. The hosted
app proxies to the edge (`CHAIN_API_URL`) for chain, history and
inference so the UI is identical everywhere; a device that is offline
shows **unavailable until it is online again** — never stale or
simulated data.

## Lab rules (no hardcodes, no simulated data)

- No symbol is hardcoded anywhere in the UI; pages ask for an
  instrument until the operator explicitly chooses one
  (`mafutani_chosen_symbol`, written only by explicit input).
- On a live node, synthetic books are excluded from quotes, screener,
  universe, and the chart reads real tick-derived bars from
  `/api/history` only.
- Stream status is honest: `CONNECTING` at page load, `LIVE` with
  server-measured latency, `DEGRADED` with 5 s re-upgrade when the
  daemon is down.

## Keeping both labs in sync

```bash
# from pinet-alpha (repo host)
git push … main                                   # Netlify auto-deploys
systemctl --user restart mafutani                 # pinet-alpha lab
rsync -az --exclude '*.db' --exclude 'data/wallets/' --exclude '.git/' \
  ./ administrator@mafutani-pi5:/home/administrator/mafutani/
ssh administrator@mafutani-pi5 \
  'echo <pw> | sudo -S systemctl restart mafutani-edge'
```

Address the Pi by its tailnet identity (`mafutani-pi5`), never a LAN
address — the LAN subnet changed twice on 2026-11-29 while the tailnet
identity stayed stable.

## Verification checklist (per device)

```
curl -s https://<device>.ts.net/api/stream/status   # mode LIVE, tps, avg_latency_ms
curl -s https://<device>.ts.net/api/status          # feeds_real / feeds_synthetic
# logged in: /api/portfolio (commcoin balance), /api/history?symbol=X&tf=1m,
# /api/universe, /api/bases, /api/admin/settings, /api/policies (16 wiki articles)
```

Full stream operations, latency, provenance and long-memory details:
[STREAMING_GUIDE.md](STREAMING_GUIDE.md).
