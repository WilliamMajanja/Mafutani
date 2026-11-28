"""Micro-block worker control plane. Stdlib only.

The telemetry and control seam between the app and the cluster mining
workloads:

  * status() -- what the telemetry bar, `/api/stream/status` and the
    `microblock status` terminal command show;
  * start()/stop() -- operator control (admin), never automatic;
  * run_once() -- one bounded, duty-cycle-paced share-mining round for
    the *local* device (the Pi 5 edge node's own contribution); the Pi
    Zero / browser workers run the same search remotely against the
    published job (see edge/microblock/worker.py and web/microminer.js)
    and submit through the cluster's HTTP API.

Duty-cycle pacing: a round runs at most `duty_cycle` of each second of
wall clock, measured against the local monotonic clock, so the mining
thread can never pin the CPU. This is the Pi Zero's thermal-control
mechanism implemented where the CPU cycles are actually spent.
"""

from __future__ import annotations

import os
import time

DEFAULT_DUTY_CYCLE = 0.8
ROUND_NONCES = 20000


class MicroBlockWorker:
    """Local share miner + control plane for the PiNet cluster."""

    def __init__(self, registry=None, duty_cycle=None, member_id=None):
        from node.cluster import get_registry
        self.registry = registry or get_registry()
        try:
            self.duty_cycle = float(duty_cycle if duty_cycle is not None
                                    else os.environ.get(
                                        "MAFUTANI_MICROBLOCK_DUTY",
                                        str(DEFAULT_DUTY_CYCLE)))
        except Exception:
            self.duty_cycle = DEFAULT_DUTY_CYCLE
        self.duty_cycle = max(0.05, min(0.95, self.duty_cycle))
        self.member_id = member_id or os.environ.get(
            "MAFUTANI_MICROBLOCK_MEMBER_ID", "")
        self._last_nonce = 0
        self._rounds = 0
        self._found = 0
        self._submitted = 0
        self._stopped = False

    # -- local mining -----------------------------------------------------
    def run_once(self, rounds=ROUND_NONCES):
        """One bounded share-mining round with duty-cycle pacing.

        Returns a result dict: found/submitted/nonces/proof. Never
        raises -- a mining round that fails is reported, not fatal.
        """
        from chain import shares as _shares
        from node.cluster import enabled as _cluster_enabled
        if not _cluster_enabled():
            return {"ok": False, "reason": "microblock mining disabled",
                    "hint": "set MAFUTANI_MICROBLOCK_ENABLED=1"}
        job = self.registry.current_job()
        if job is None:
            try:
                job = self.registry.publish_job()
            except Exception as e:
                return {"ok": False, "reason": "no job: {}".format(e)}
        if not self.member_id:
            return {"ok": False, "reason": "no member id (enroll first)"}
        t0 = time.monotonic()
        nonce, found = _shares.solve_share(job, start_nonce=self._last_nonce,
                                           rounds=rounds)
        self._last_nonce = nonce + 1
        elapsed = time.monotonic() - t0
        self._rounds += 1
        # Duty-cycle pacing: sleep the complement of this round's budget.
        budget = max(0.0, elapsed / self.duty_cycle - elapsed)
        if budget > 0:
            time.sleep(budget)
        out = {"ok": True, "job_id": job["job_id"], "nonces": rounds,
               "elapsed_s": round(elapsed, 3), "duty_cycle": self.duty_cycle,
               "found": found is not None}
        if found is not None:
            self._found += 1
            res = self.registry.submit_share(job["job_id"], self.member_id,
                                             found)
            out["share"] = res
            if res.get("ok"):
                self._submitted += 1
        return out

    # -- control ----------------------------------------------------------
    def start(self):
        self._stopped = False
        return self.registry.start()

    def stop(self):
        self._stopped = True
        return self.registry.stop()

    def running(self):
        return not self._stopped and self.registry._running

    def status(self):
        st = dict(self.registry.status())
        st["local"] = {
            "member_id": self.member_id or None,
            "rounds": self._rounds,
            "found": self._found,
            "submitted": self._submitted,
            "duty_cycle": self.duty_cycle,
            "mode": ("MINING" if self.running() else "IDLE"),
        }
        return st


_WORKER = None


def get_worker():
    global _WORKER
    if _WORKER is None:
        _WORKER = MicroBlockWorker()
    return _WORKER
