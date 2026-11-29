# Hardware Reward Ladder (Block Capture Weights)

Which machine configurations lead to the **highest block-reward capture
credit**. The ladder is deliberately anti-GPU-farm: high rewards go only
to **Raspberry Pis**, so SBC mining (and edge AI) beats buying GPU rigs.

Weights are **incentive policy for capture-credit attribution** — not
consensus security, not a promise of value. Source of truth:
`node/cluster.py` (`base_weight`, hardware multipliers).

## The ladder (with the default cluster multiplier 1.5)

| Rank | Machine configuration | Capture weight | How it is computed |
|---|---|---|---|
| 🥇 Highest | **Raspberry Pi + AI hat (Hailo)** | **3.0** | SBC 1.0 × hat 2.0 × cluster 1.5 |
| 🥈 High | **Raspberry Pi + SSD/NVMe** | **2.25** | SBC 1.0 × SSD 1.5 × cluster 1.5 |
| 🥉 High | **Hatless Raspberry Pi** | **1.5** | SBC 1.0 × cluster 1.5 |
| Mid | Other SBC (non-Raspberry) | 0.9 | 0.6 × cluster 1.5 |
| Mid | Mobile / tablet (browser mining) | 0.9 | 0.6 × cluster 1.5 |
| Low | Mac mini / Apple silicon | 0.3 | 0.2 × cluster 1.5 |
| Meager | GPU mini-PC / desktop GPU | 0.225 | 0.15 × cluster 1.5 |

**Duty/thermal violators: weight 0** for the current window (CPU duty
cycle cap 80%, max temperature 75 °C).

## How capture credit is attributed

Each cluster member's **capture credit** is the sum of the **weights of
its verified shares** (server-side verification against the chain's own
PoW). Block-reward attribution is computed from that credit — the
ladder weights above are what multiplies a member's verified shares, so
a Pi 5 + AI hat earns roughly **13× a GPU mini-PC** for the same work.

Device attestation is a best-effort fingerprint (model, hat presence,
storage class) and can in principle be spoofed; it is **incentive
policy, not consensus security**.

## How to maximize your rewards

1. **Pi 5 + Hailo-10H AI hat** — the hat multiplier (2.0) dominates the
   ladder. This is the single best configuration (weight 3.0).
2. Add **NVMe/SSD storage** (SSD multiplier 1.5) — a Pi 5 + hat + SSD
   reaches the top of the ladder.
3. Keep the node **cool and under the duty cap** — a member that
   violates duty (≤80%) or temperature (≤75 °C) earns **zero** for that
   window, regardless of hardware.
4. Onboard with the one-command invite (per-member bearer tokens, own
   Tailscale): `scripts/cluster_onboard.sh <edge-url> <invite> <name> <weight>`.

## Tuning (operator, env vars)

| Knob | Default | Meaning |
|---|---|---|
| `MAFUTANI_HAT_MULTIPLIER` | 2.0 | AI hat on a Raspberry Pi |
| `MAFUTANI_SSD_MULTIPLIER` | 1.5 | NVMe/SATA SSD storage |
| `MAFUTANI_CLUSTER_MULTIPLIER` | 1.5 | Global cluster multiplier |
| `MAFUTANI_NON_RPI_SBC_WEIGHT` | 0.6 | Other SBCs (below Raspberry Pi) |
| `MAFUTANI_GPU_DESKTOP_WEIGHT` | 0.15 | GPU mini-PC / desktop |
| `MAFUTANI_APPLE_WEIGHT` | 0.2 | Mac mini / Apple silicon |

Also `MAFUTANI_DUTY_CYCLE` (0.8) and `MAFUTANI_MAX_TEMP_C` (75.0) for
the zero-weight duty/thermal window.

## Live reference

`GET /api/node/cluster/status` returns `class_weights`,
`hardware_multipliers`, the `ladder` table above, and per-member
`credit` (capped to the most recent 200 members) — so you can confirm
exactly what your device is earning.
