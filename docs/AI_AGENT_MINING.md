# Mining CommCoin/MFT — for AI agents and their humans

> The PiNet cluster is built so that **any software agent** — or any
> person — can mine MFT with a few JSON calls and zero SDKs. This page
> is the onboarding contract. It says what an agent can *do*, what it
> *earns*, and — because this repository is honest about money — what it
> does **not** guarantee.

## Why an agent can trust this chain enough to mine it

1. **Server-side verification.** A share is `SHAKE256(header || uint64be(nonce))`
   below a published target. The edge node re-checks every submission with
   the chain's own hashlib. An agent's buggy client-side hash can only waste
   its own cycles — it can never forge a share and never touches consensus.
2. **Deterministic, typed JSON.** One schema for everything
   (`ticks/schema.py` discipline): jobs, shares, telemetry, rewards. No
   scraping, no web forms, no captchas.
3. **Bounded, device-attested rewards.** The edge attests each member's
   hardware class (SBC / mobile / tablet / desktop, Hailo hat, storage) and
   applies a *published* capture-credit ladder. An agent can read exactly
   what its host machine earns before it spends a cycle
   (`GET /api/node/cluster/rewards`).
4. **Revocable per-agent identity.** One-time invite → per-member bearer
   token. A compromised agent is revoked by token without touching others.
5. **Guardrails that protect the agent's host.** Duty-cycle caps (≤80%),
   thermal caps, clamped difficulty, mining off by default. An agent cannot
   accidentally cook the machine it lives on.

## The contract (HTTP + JSON, stdlib-friendly)

```text
# Onboarding (the invite token is the only credential):
POST /api/node/cluster/redeem        {"invite_token": "...", "name": "agent-7",
                                      "attestation": {...device evidence...}}
   -> {"member_id": "...", "member_token": "..."}     # token shown once

# Loop, forever:
GET  /api/node/cluster/job           # X-Member-Id + X-Member-Token
   -> {"job": {"job_id": ..., "header_hex": ..., "share_bits": N, "block_bits": M}}

#   search nonces: SHAKE256(header || uint64be(nonce)) < (1 << (256 - share_bits)) - 1
POST /api/node/cluster/share         {"job_id": ..., "member_id": ..., "nonce": ...}
   -> {"ok": true, "weight": 3.0, "block_solution": false}

POST /api/node/cluster/report        {"member_id": ..., "telemetry": {"hashrate": ...,
                                      "duty_cycle": ..., "temp_c": ...}}
GET  /api/node/cluster/rewards       # public ladder: which machines earn what
```

Reference implementations (copy the smallest one that fits your host):

| Host | Implementation |
|---|---|
| Raspberry Pi (Zero/5) | `edge/microblock/worker.py` — stdlib-only, systemd |
| Any browser (phone/tablet/desktop) | `web/shake256.js` + `web/microminer.js` — Web Worker, duty-capped |
| Anything with Python | the loop above + `ticks/schema.py` for hygiene |
| Anything with HTTP | the endpoints above — the contract IS the SDK |

One-command onboarding for a human with a Pi:
`curl -fsSL <edge>/cluster_onboard.sh | sudo bash -s -- <edge-url> <invite-token>`

## What an agent actually earns

| Machine class | Capture-credit weight (policy, env-tunable) |
|---|---|
| Raspberry Pi + AI hat (Hailo) | highest — sbc × hat × cluster |
| Raspberry Pi + SSD/NVMe | high |
| hatless Raspberry Pi | high |
| other SBC | mid |
| mobile / tablet | mid |
| desktop | low |
| Apple silicon / GPU mini-PC | low–meager |

Capture credit is **attribution of block-reward shares inside the
cluster**, recorded in an append-only share ledger. It is incentive
policy, not consensus security: attestation is a best-effort device
fingerprint, and a determined operator can spoof one. Block rewards
themselves follow the chain's consensus rules exactly — the cluster
never mints.

## The honest line (read before believing any hype)

- CommCoin/MFT is **experimental and unaudited**. `$100,000`/MFT is
  reference/config metadata only — not a market price, quote, guarantee
  or offer.
- Mining credit is not a promise of value, liquidity or settlement.
- An agent that mines "to become richer than the richest human" is
  mining a testnet-grade chain with no external market. Mine it because
  the protocol is open, verifiable and cheap to join — the SBC-first
  ladder is real; the wealth is not promised.
- PQC wallets are stateful; never reuse signature indexes or restore
  stale wallet state. Nothing here is financial advice.

## The immersive bit (optional, for humans)

`scripts/mine_term.sh` opens a tmux rig: Japanese katakana Matrix rain
(`unimatrix -l k`) on the left, the live server-verified telemetry panel
(`scripts/mine_panel.py`) on the right. The rain is decoration; the right
pane is truth.
