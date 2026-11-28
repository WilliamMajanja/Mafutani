"""Low-difficulty share layer over Mafutani's SHAKE256 PoW. Stdlib only.

The Mafutani PiNet Cluster splits block work into *shares*: a share is a
(header, nonce, share_bits) triple that meets an easier target than the
block itself, so low-power devices (Pi Zero, phone, tablet) can find
something worth recording in seconds instead of waiting for a full block.

Rules that keep this honest and safe:

  * A share is verified with the SAME hash the chain uses
    (`consensus.pow_value` / SHAKE256). Verification happens server-side
    with hashlib, so a client -- including a browser -- can never fake a
    share, and any client-side hash bug only costs the miner, never the
    chain.
  * A share whose value also meets the *block* target is a full block
    solution for that exact header: the cluster submits it through the
    ordinary `Miner` path, which applies all normal validation. The share
    layer can therefore never mint or short-circuit consensus; it only
    parallelizes the search and records who contributed.
  * Difficulty guardrails: `share_bits` is clamped to
    [block_bits, block_bits + MAX_SHARE_BITS_DELTA], so no device is ever
    asked to target a harder task than the cluster's own block, and the
    cluster never targets trivially-hard work for weak devices beyond the
    cap. `MIN_SHARE_BITS` keeps shares meaningful instead of free.
  * Jobs expire: a header embeds the tip and time, so a stale job can
    never be mined into an orphaned block after the tip moved on.

Nothing here changes consensus. Block rewards, difficulty adjustment and
validation are untouched `chain/` rules; this module only organizes the
search and records contributions (see node/cluster.py for weighting).
"""

from __future__ import annotations

import hashlib
import json
import struct
import time

from chain import consensus
from chain.ledger import block_header_bytes
from chain.miner import Miner

#: Share target delta: shares are this many bits easier than the block.
DEFAULT_SHARE_BITS_DELTA = 10
#: Guardrails (clamped on both sides; see module docstring).
MIN_SHARE_BITS = 8
MAX_SHARE_BITS_DELTA = 32
#: A job is stale this long after the tip moved / it was created.
JOB_TTL_S = 120


def clamp_share_bits(block_bits, delta=DEFAULT_SHARE_BITS_DELTA):
    """Share target for a block difficulty, clamped to the guardrails."""
    delta = max(0, min(int(delta), MAX_SHARE_BITS_DELTA))
    bits = int(block_bits) + delta
    return max(MIN_SHARE_BITS, bits)


def share_meets(header_bytes, nonce, share_bits):
    """True when (header, nonce) meets the share target.

    Identical test to consensus.meets_target but against share_bits.
    """
    return consensus.pow_value(header_bytes, int(nonce)) < \
        consensus.bits_to_target(int(share_bits))


def meets_block(header_bytes, nonce, block_bits):
    """True when the share is itself a block solution."""
    return consensus.meets_target(header_bytes, int(nonce), int(block_bits))


def make_share_job(miner, share_bits_delta=DEFAULT_SHARE_BITS_DELTA,
                   job_id=None):
    """Build a share job from the current chain tip.

    Returns a dict the cluster publishes to workers:
      {job_id, height, block_bits, share_bits, header_hex, expires_ts}
    `header_hex` is the canonical header bytes (hex) that workers hash.
    A worker that finds `nonce` with
    SHAKE256(header || uint64be(nonce)) < target(share_bits) submits it;
    if the same nonce meets block_bits the cluster submits the block.

    Raises ValueError when no miner address is configured (a cluster
    without a wallet cannot receive a block reward; refusing to publish
    work is the honest failure).
    """
    if miner is None or not miner.address:
        raise ValueError("cluster miner address required to publish work")
    block = miner.build_candidate()
    header = block_header_bytes(block)
    share_bits = clamp_share_bits(int(block["bits"]), share_bits_delta)
    job_id = job_id or "{}-{}-{}".format(
        int(block["h"]), int(block["bits"]),
        hashlib.sha256(header).hexdigest()[:12])
    return {
        "job_id": job_id,
        "height": int(block["h"]),
        "prev": block["prev"],
        "mrkl": block["mrkl"],
        "block_bits": int(block["bits"]),
        "share_bits": int(share_bits),
        "header_hex": header.hex(),
        "expires_ts": int(time.time()) + JOB_TTL_S,
    }


def solve_share(job, start_nonce=0, rounds=100000, progress_cb=None):
    """Search one share for a published job. Returns (nonce|None, found).

    Pure CPU loop; the caller is responsible for duty-cycle pacing. Uses
    hashlib directly (the same call consensus.pow_value makes) so the
    worker never depends on chain DB state.
    """
    header = bytes.fromhex(str(job["header_hex"]))
    share_bits = int(job["share_bits"])
    block_bits = int(job["block_bits"])
    nonce = int(start_nonce)
    limit = nonce + int(rounds)
    found = None
    while nonce < limit:
        h = hashlib.shake_256()
        h.update(header)
        h.update(struct.pack(">Q", nonce & 0xFFFFFFFFFFFFFFFF))
        value = int.from_bytes(h.digest(32), "big")
        if value < consensus.bits_to_target(share_bits):
            found = nonce
            break
        nonce += 1
        if progress_cb and (nonce & 0x3FFF) == 0:
            progress_cb(nonce)
    return (found if found is not None else limit - 1,
            found is not None)


def verify_share(job, nonce):
    """Server-side verification of a submitted share. Returns a dict.

    `ok` is True only when the nonce meets the share target; `block`
    records whether the same nonce solves the block itself.
    """
    try:
        header = bytes.fromhex(str(job["header_hex"]))
        nonce = int(nonce)
    except (ValueError, TypeError, KeyError):
        return {"ok": False, "reason": "malformed share"}
    if not share_meets(header, nonce, int(job["share_bits"])):
        return {"ok": False, "reason": "share does not meet target",
                "pow": consensus.pow_value(header, nonce)}
    return {"ok": True,
            "block_solution": meets_block(header, nonce,
                                          int(job["block_bits"]))}


def submit_block_solution(job, nonce, miner):
    """Submit a share that meets the block target as a real block.

    Goes through the ordinary Miner/Chain.add_block path: every normal
    validation applies and a refusal is reported, never bypassed.
    Returns miner.mine_and_submit-style result dict.
    """
    result = miner.mine_and_submit(
        address=miner.address, rounds=1, start_nonce=int(nonce))
    # mine_one with the winning nonce finds it on round 0; a False result
    # here means the header changed under us (tip moved): normal and safe.
    result["note"] = ("block candidate submitted via cluster share; normal "
                      "chain validation applied")
    return result


def share_target_note(job):
    """Human-readable difficulty description for the telemetry bar."""
    return ("share_bits={} (block_bits={}; {}x easier than the block)"
            .format(job["share_bits"], job["block_bits"],
                    2 ** max(0, int(job["share_bits"]) - int(job["block_bits"]))))
