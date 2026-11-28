# Mafutani Edge Stack — Pi 5 + Hailo-10H + Pi Zero Cluster

The edge stack is the third-party-hosted half of the sovereign
tick-streaming platform. **Nothing in this directory is imported by the
Mafutani app tree** — the app stays stdlib-only (enforced by
`tests/test_zero_dependency.py`, which exempts `edge/` exactly like
`services/`). The two halves share only the stdlib `ticks/` core and the
cluster HTTP API.

## Layout

| Path | What it is |
|---|---|
| `gateway/app.py` | Optional FastAPI/uvicorn twin of the in-app gateway (`/ws/ticks`, `/stream/ticks`, `/api/stream/status`). Same ticks/ core. |
| `hailo/worker.py` | HailoRT inference sidecar. Consumes rolling tick windows + news; publishes `data/hailo_status.json` for the telemetry bar; **CPU fallback by design** when `/dev/hailo0` or the SDK is absent. |
| `microblock/worker.py` | **Pi Zero cluster miner.** stdlib-only, headless, duty-cycle-capped (≤80% default), thermal-capped, enrolls into the PiNet cluster and mines clamped low-difficulty shares toward the CommCoin chain tip. |
| `nautilus.Dockerfile`, `docker-compose.arm64.yml` | QuestDB + NautilusTrader worker on ARM64. |
| `systemd/*.service` | Edge daemon, Hailo sidecar, Pi Zero worker units. |
| `requirements.txt` | FastAPI/uvicorn/NautilusTrader for the edge venv (Hailo SDK is installed via the Hailo installer; see runbook). |

## One-line boot (Pi 5)

```bash
sudo systemctl enable --now mafutani-edge hailo-sidecar
docker compose -f edge/docker-compose.arm64.yml up -d   # QuestDB + Nautilus worker
```

## One-line boot (Pi Zero)

```bash
# copy worker.py + the systemd unit, set MAFUTANI_CLUSTER_URL/TOKEN, then:
sudo systemctl enable --now pizero-microblock
```

## Safety posture (unchanged from the repo-wide stance)

* Live execution: paper by default; live requires `LIVE_TRADING_ENABLED`,
  a configured venue, tier permission and explicit `confirm:true` — in
  the app AND in the worker. Acceptance is never reported as a fill.
* Micro-block mining: off unless `MAFUTANI_MICROBLOCK_ENABLED=1`, clamped
  share difficulty, ≤80% CPU duty, thermal caps, isolated from the
  execution engine (no import path exists).
* NPU: advisory signals only. Deterministic risk limits and human
  confirmation are the only things that can route an order.
* Everything remains experimental/unaudited. See `docs/POLICIES.md`,
  `SECURITY.md` and `docs/EDGE_PI5_PIZERO_RUNBOOK.md`.
