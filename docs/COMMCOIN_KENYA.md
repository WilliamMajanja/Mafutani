# CommCoin, the Raspberry Pi gold rush, and crypto tourism in Kenya

> The strategy page: how the Mafutani stack turns cheap, SBC-first
> hardware into a Kenyan network effect — stated with the same honesty
> the rest of this repository insists on.

## The thesis, stated plainly

The PiNet cluster inverts the GPU-farm economics that broke
one-CPU-one-vote. A Raspberry Pi Zero costs about a lunch; a Pi 5 with a
Hailo-10H hat is a workstation. The reward ladder is deliberately
**distribution-weighted**: the cheapest, most widely deployed hardware
earns the best capture credit, and the transparent ladder is published
at `/api/node/cluster/rewards` so nobody has to trust marketing.

Because every share is verified server-side against the chain's own
SHAKE256, a mining device cannot cheat; because onboarding is one
command over the owner's own Tailscale, joining takes minutes; because
the MFT faucet drops the first coins on signup, a newcomer holds MFT
before they understand a blockchain. That is the flywheel: **cheap
hardware + zero-friction onboarding + verifiable attribution**.

## What the Pi gold rush actually means (and what it doesn't)

* **Real:** SBC-first weighting, attestation of hats/storage, invite
  onboarding, per-member bearer tokens, the browser miner for phones,
  the faucet, referral commissions in MFT, and a Daraja (M-Pesa)
  off-ramp for every user tier.
* **Honest limits:** MFT is experimental/unaudited; `$100,000`/MFT is
  reference metadata, not a price; capture credit is attribution, not
  spendable MFT until paid out; the faucet dispenses network access,
  not wealth; Daraja acceptance is not settlement. A "gold rush" is an
  adoption story — **value, liquidity and settlement are not promises
  this code can make.**

## Why Kenya is the right place for this experiment

* M-Pesa taught the world mobile money at scale; Daraja is its API.
  The MFT → M-Pesa off-ramp rides rails Kenyans already trust.
* Raspberry Pi-class hardware is affordable and serviceable locally;
  the PiNet cluster's real competition is not a GPU farm but the
  nearest import counter.
* Crypto tourism: mining rigs that look like the Matrix (katakana
  rain + live telemetry), a faucet that hands visitors their first
  coins, and an earnings page that shows exactly what their device
  earned — the tourist experience IS the onboarding funnel.

## The mechanisms, in one table

| Mechanism | Where |
|---|---|
| MFT faucet (operator-funded, rate-limited) | `/api/faucet`, `faucet claim` in OpenTerminal, `core/faucet.py` |
| Referral commissions in MFT (all tiers) | `/api/referrals/me`, `core/referrals.py` |
| Earnings view: wallet + referrals + mining + paper P&L | `/api/offramp/mpesa/info` (`earnings`), `minting/earnings.py` |
| M-Pesa off-ramp for every user (MFT and earnings) | `/api/offramp/mpesa*`, `minting/mpesa_offramp.py`, treasury payouts in `core/referrals.settle_with_mft` |
| Machine reward ladder (public) | `/api/node/cluster/rewards` |
| One-command Pi onboarding (own Tailscale) | `curl <edge>/cluster_onboard.sh` |
| AI-agent onboarding contract | `docs/AI_AGENT_MINING.md` |

## The honest line

This document describes what the code does. It does not promise that
CommCoin/MFT will appreciate, that any tourist will earn more than they
spend, or that this project is licensed, audited or compliant anywhere.
Adoption stories are hypotheses; the mechanisms above are the
experiments that test them.
