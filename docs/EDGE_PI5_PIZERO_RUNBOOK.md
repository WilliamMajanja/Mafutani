# Mafutani Edge Runbook — Pi 5 + Hailo-10H, Pi Zero Cluster, Netlify/Neon

> The operator runbook for the sovereign tick-streaming, edge-AI and
> micro-block stack. Everything here preserves the existing **Netlify**
> build/deploy and **Neon** persistence workflow — the edge stack is
> additive, and the hosted deployment works with or without it.

---

## 0. The architecture in one paragraph

Mafutani is stdlib-only Python (enforced by `tests/test_zero_dependency.py`)
plus a Netlify/Neon TypeScript port. The edge stack adds a deterministic
tick pipeline on the Pi 5 (`ticks/` core, stdlib), a hot time-series store
(QuestDB), a NautilusTrader execution worker, a Hailo-10H inference
sidecar, and an SBC-first PiNet cluster of Pi Zero micro-block miners.
Raw ticks never touch Neon: the edge node aggregates ticks into 1m
candles and POSTs batched checkpoints to `/api/stream/checkpoints`
(operator-token gated), which upserts through the existing Neon pool.

```
                     ┌────────────────────────────────────────────┐
   exchange WS ─────►│ Pi 5 edge node                             │
   tick replay ─────►│  app.py + ticks/ engine (stdlib, CPU)      │
   simulator (dev) ─►│  ├─ ring buffers → hub → /ws/ticks /stream │
                     │  ├─ QuestDB ILP (hot ticks)                │
                     │  ├─ 1m candle aggregation                  │
                     │  │    └─ batched checkpoints ──┐           │
                     │  ├─ NautilusTrader worker :8041│           │
                     │  ├─ Hailo sidecar (NPU/CPU-FB) │           │
                     │  └─ PiNet cluster registry     │           │
                     └──────────────┬─────────────────┼───────────┘
            Pi Zero cluster miners ◄┘ (shares)        ▼
                                Netlify + Neon (checkpoint upsert,
                                accounts/tiers/journal/backtests)
```

## 1. Netlify + Neon preservation (what you must NOT change)

* `netlify.toml` keeps its build command, publish dir, redirects and
  headers. The only edit made by this overhaul is an additive `ws:
  wss:` entry in `connect-src` (WebSocket streaming). Do not remove it
  and do not add anything else without re-checking `npm run build`.
* Neon: `DATABASE_URL`, `NEON_REALTIME_URL`, the S3 bucket and the AI
  gateway stay exactly as configured. The checkpoint endpoint uses the
  existing `db()` pool and the existing `candles_1m` table
  (`UNIQUE(symbol, ts)`); no migration is required.
* The hosted frontend shows `STREAM DEGRADED` when no edge daemon is
  reachable and keeps polling `/api/quotes` — the pre-overhaul behavior.
* Optional: set `MAFUTANI_STREAM_URL=https://edge.mafutani.org` in the
  Netlify env to point the hosted UI at a public edge gateway.

## 2. Pi 5 setup (primary edge node)

Hardware: Raspberry Pi 5, 16 GB, NVMe SSD, Hailo-10H AI HAT (40 TOPS),
Debian Trixie or Raspberry Pi OS 64-bit.

```bash
# 2.1 Base OS tuning (one-time)
sudo rpi-eeprom-update -a                       # latest bootloader
sudo apt update && sudo apt install -y git python3-venv

# NVMe: PCIe gen 3 + ASPM for thermals (config.txt / cmdline):
#   dtparam=pciex1_gen=3
#   pcie_aspm=off
# Boot from NVMe per Raspberry Pi docs if desired.

# 2.2 Clone and set up
git clone https://github.com/WilliamMajanja/Mafutani.git ~/mafutani
cd ~/mafutani
cp .env.example .env.local    # then fill in the operator values

# 2.3 QuestDB (hot tick store)
docker compose -f edge/docker-compose.arm64.yml up -d questdb
# ILP/HTTP on :9000, REST on :9009.

# 2.4 NautilusTrader worker (isolated execution engine)
docker compose -f edge/docker-compose.arm64.yml up -d nautilus
# Paper by default (NAUTILUS_TRADING_MODE=paper). NEVER set live without
# LIVE_TRADING_ENABLED=1, a venue, and explicit operator confirmation.

# 2.5 Edge daemon (tick engine + gateway)
sudo cp edge/systemd/mafutani-edge.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mafutani-edge
# Live feeds: MAFUTANI_TICKS_SOURCE=websocket (see ticks/sources.py) or
# http_poll; replay: MAFUTANI_TICKS_SOURCE=replay + MAFUTANI_TAPE_PATH.

# 2.6 Hailo sidecar
# Install HailoSDK via the official Hailo installer, then:
sudo cp edge/systemd/hailo-sidecar.service /etc/systemd/system/
sudo systemctl enable --now hailo-sidecar
# Status: `npu status` in OpenTerminal, or GET /api/stream/status:
#   NPU: HAILO-10H ONLINE  |  WORKER OFFLINE  |  CPU FALLBACK
```

## 2a. The ultimate rig: KDE gaming + mining on the Pi 5 (verified build)

The edge Pi doubles as a desktop gaming/mining rig. Proven package set
on Debian Trixie + rpi kernel (all from repos, no third-party sources):

```bash
# Hailo-10H AI HAT (NPU — 40 TOPS AI compute, top mining tier):
sudo apt update && sudo apt install -y hailo-h10-all
sudo sh -c 'echo "dtparam=pciex1_gen=3" >> /boot/firmware/config.txt'  # Gen 3
sudo reboot        # loads hailo1x_pci; verify: ls /dev/hailo0 && hailortcli fw-control identify

# One-shot equivalent of the whole section (KDE + Terminator + tmux,
# Mesa/Vulkan, Wine + Box64, OpenCode, unimatrix, sddm AUTO-LOGIN,
# plus the DKMS rebuild notes for kernel upgrades):
#   sudo bash scripts/pi_desktop.sh

# KDE Plasma desktop + Terminator:
sudo apt install -y kde-plasma-desktop sddm terminator

# Gaming: the Pi 5's VideoCore VII renders via Mesa/v3dv (Vulkan);
# the Hailo-10H is NOT a rendering GPU — it accelerates AI workloads.
sudo apt install -y mesa-vulkan-drivers vulkan-tools libgl1-mesa-dri mesa-utils libegl1 libgles2

# Windows games: Wine 10 (arm64 native + ARM64EC) + Box64 (x86_64 emulation):
sudo apt install -y wine wine64 winetricks box64

# Immersive mining rig (katakana Matrix rain + live telemetry):
sudo apt install -y tmux
sudo curl -fsSL https://raw.githubusercontent.com/will8211/unimatrix/master/unimatrix.py \
     -o /usr/local/bin/unimatrix && sudo chmod +x /usr/local/bin/unimatrix
bash scripts/mine_term.sh          # tmux: unimatrix -l k  |  mine_panel.py
```

Clustering transport: the stack is transport-agnostic — services bind
`0.0.0.0`, workers take any `MAFUTANI_CLUSTER_URL`. Wi-Fi works for
share mining (tiny messages); Ethernet is recommended for the tick
gateway fan-out and for the edge's own feed ingest (lower jitter).
**Tailscale** gives every cluster node its own encrypted path and the
seamless onboarding flow of §3:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up     # open the printed URL to authorize; hostname appears on the tailnet
```

The Pi+hat combo earns the highest capture-credit tier (sbc × hat ×
cluster); see `/api/node/cluster/rewards` and `docs/AI_AGENT_MINING.md`.

## 3. Pi Zero cluster nodes (micro-block mining)Requirements: Raspberry Pi Zero (2W or any), 512MB class, Raspberry Pi
OS Lite, on a network, clock set. **The Pi owner's own Tailscale is the
preferred transport** — no shared WiFi, no shared tailnet, no shared
cluster secret.

### 3.1 Onboarding in one command (recommended)

On the edge (operator, one-time per Pi):
```bash
# OpenTerminal (admin) or the API:
#   POST /api/node/cluster/invites   {"cluster_id":"pi-cluster-a","max_uses":1}
# returns {"invite_token": "mft_invite_..."} — shown once, only its hash is stored.
```

On the Pi (owner — no repo clone, no pip, no Docker):
```bash
curl -fsSL https://edge.mafutani.org/cluster_onboard.sh | sudo bash -s -- \
    https://edge.mafutani.org mft_invite_... pi-cluster-a 0.8
```

What happens: the script downloads the stdlib-only worker, redeems the
one-time invite for a **per-member bearer token** (stored root-only,
mode 600), installs a systemd unit (MemoryMax=256M, CPUQuota=80%) and
starts mining. The device attests itself (device-tree/cpuinfo/arch) and
earns the SBC reward weight. Revoke any single Pi without touching the
rest: `POST /api/node/cluster/token/revoke {"member_id": ...}` (admin).

### 3.2 Tailscale connectivity patterns (all supported)

| Pattern | EDGE_URL example |
|---|---|
| Same tailnet as the edge | `https://edge.tail9f4a65.ts.net` (operator: `tailscale serve --bg 8000` on the edge, or enable HTTPS/Funnel) |
| Own tailnet + node sharing | the operator shares the edge node into the owner's tailnet (`tailscale node share`) |
| Public HTTPS | `https://edge.mafutani.org` (Netlify-hosted API or a reverse proxy to the edge) |

`MAFUTANI_CLUSTER_URL` accepts any of these; the worker authenticates
with its per-member token over TLS, so the path need not be trusted.

### 3.3 Manual install (legacy shared-secret path, operators only)

```bash
mkdir -p ~/mafutani-edge-worker && cd ~/mafutani-edge-worker
scp administrator@<pi5>:/home/pi/mafutani/edge/microblock/worker.py .
sudo cp worker.py /opt/mafutani/worker.py
# copy edge/systemd/pizero-microblock.service, set MAFUTANI_CLUSTER_URL
# and MAFUTANI_CLUSTER_TOKEN (shared secret), enable --now
```

### 3.4 Env vars (invite flow uses MAFUTANI_CLUSTER_INVITE)

```text
MAFUTANI_MICROBLOCK_ENABLED=1
MAFUTANI_CLUSTER_URL=https://edge.mafutani.org    (any tailnet/HTTPS path)
MAFUTANI_CLUSTER_INVITE=mft_invite_...            (one-time; yields a per-member token)
MAFUTANI_CLUSTER_ID=pi-cluster-a
MAFUTANI_MICROBLOCK_DUTY=0.8          # <= 80% CPU duty (default cap)
MAFUTANI_MICROBLOCK_MAX_TEMP_C=75     # thermal cap
```

Guardrails (enforced, not advisory):

| Control | Where | Default |
|---|---|---|
| Mining off by default | `MAFUTANI_MICROBLOCK_ENABLED` | off |
| Share difficulty clamp | `chain/shares.py` | block_bits..block_bits+32 |
| CPU duty-cycle cap | worker + registry policy | ≤ 80% |
| Thermal cap | worker (`/sys/class/thermal/...`) | 75°C |
| Isolation from execution | no import path to `brokers/` | structural |
| Member cap / rate limits | `node/cluster.py` | 128 members |

Reward weighting (incentive policy, NOT consensus security):
`sbc 1.0 · mobile 0.6 · tablet 0.6 · desktop 0.4 · other 0.25`, ×1.5 for
attested cluster members; duty/thermal violators are weighted 0 for the
window. A share that solves the block is submitted through the ordinary
`Miner` path — all normal chain validation applies.

## 4. Mobile / tablet / desktop participation

Any browser can mine cluster shares: open Mafutani, terminal → `cluster
status` shows the current job; the web miner (`web/microminer.js` +
`web/shake256.js`) probes nonces with the device-class attestation from
the User-Agent. Every share is verified server-side with the chain's
own SHAKE256 — a client-side bug can only cost the miner, never the
chain. Mobile/tablet devices earn the mobile/tablet class weight.

## 5. Memory / NVMe / thermal tuning notes

* **Pi 5**: tick ingestion, hub and gateway are CPU-bound and tiny
  (ring buffers are preallocated; see `ticks/ring.py`). QuestDB writes
  are batched ILP POSTs (see `ticks/store.py`) — NVMe-friendly, few
  round trips. Keep `MAFUTANI_TICKS_STORE=questdb` for multi-day hot
  history or `sqlite` for a single-node rolling tape.
* **Pi Zero**: ~512MB is plenty — the worker is one stdlib file. The
  systemd unit pins `MemoryMax=256M` and `CPUQuota=80%`.
* **Thermal**: duty-cycle pacing in the worker (mine ≤80% of each
  second), `MAX_TEMP_C` stop, and the Hailo sidecar never runs on the
  tick hot path.

## 6. Offline replay vs live feeds

```bash
# Deterministic offline day-one mode (zero API keys):
MAFUTANI_TICKS_ENABLED=1 MAFUTANI_TICKS_SOURCE=sim python3 app.py

# Replay a recorded tape (JSONL ticks; data/tapes/):
MAFUTANI_TICKS_ENABLED=1 MAFUTANI_TICKS_SOURCE=replay \
MAFUTANI_TAPE_PATH=data/tapes/session.jsonl python3 app.py

# Live (Kraken-style public WebSocket; see ticks/sources.py for adapters):
MAFUTANI_TICKS_ENABLED=1 MAFUTANI_TICKS_SOURCE=websocket \
MAFUTANI_WS_URL=wss://ws.kraken.com python3 app.py
```

## 7. Verification checklist

```bash
python3 -m pytest -q                        # full suite (stdlib + ticks + securities)
npm run build                               # Netlify TS port typecheck
node --check web/tickstream.js              # frontend syntax
curl -s localhost:8000/api/stream/status    # engine/NPU/microblock telemetry
curl -s 'localhost:8000/stream/ticks?symbols=BTCUSD'  # SSE tick stream
# OpenTerminal: stream status | npu status | engine status |
#               microblock status | cluster status | attest status |
#               sec status | tbill 0.12 91 | trial
```

## 8. Operational cautions (read twice)

* **Live trading** is gated in three places (app, adapter, worker):
  `LIVE_TRADING_ENABLED=1`, tier `live_enabled`, explicit `confirm:true`.
  NautilusTrader acceptance is `open`, never `filled` — reconcile by
  order id on a 504 before retrying.
* **The MT5 bridge is deprecated**: off unless
  `MAFUTANI_ALLOW_DEPRECATED_MT5=1` (Python) or `MT5_BRIDGE_URL` is
  still configured (Netlify). Migrate to the Nautilus worker.
* **PiNet cluster is experimental/unaudited.** Attestation is a
  best-effort fingerprint (spoofable in principle); it weights
  capture-credit, never consensus. Chain security comes from the
  SHAKE256 PoW itself. `$100,000`/MFT is reference metadata only.
* **Securities/accounting workflows** are technical plumbing, not a CMA
  brokerage licence, not tax/IFRS advice, not settlement. Becoming a
  broker in Kenya requires Capital Markets Authority licensing.
* Never commit `.env`, Daraja credentials, wallet seeds, or tokens.
