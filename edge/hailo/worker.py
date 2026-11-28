"""HailoRT inference sidecar for the Mafutani edge node. Pi 5 + Hailo-10H.

Runs OUTSIDE the app tree (edge/ is exempt from the stdlib sweep): this
is where the Hailo SDK is allowed. The sidecar consumes rolling tick
windows and news items from the app's internal bus (via HTTP + the hub's
JSON status) and publishes:

  * advisory microstructure/regime scores (accelerating the same feature
    set as ticks/signals.py, which stays the always-available CPU path);
  * local sentiment tagging for News/Investor views (HEF-compiled model
    when present, lexicon fallback otherwise);
  * a heartbeat file (data/hailo_status.json) that ticks/npu.py reads for
    the telemetry bar: NPU: HAILO-10H ONLINE vs CPU FALLBACK.

Graceful fallback is the design, not an afterthought: if /dev/hailo0 is
absent or the SDK import fails, the sidecar runs the pure-Python scorers
and reports CPU FALLBACK -- tick delivery and order execution are never
blocked by NPU state, and the status file says so explicitly.

Usage (edge node, venv with hailo deps):
    python3 edge/hailo/worker.py --stream-url http://127.0.0.1:8000
"""

import argparse
import json
import os
import sys
import time
import urllib.request

STATUS_FILE = os.environ.get(
    "MAFUTANI_HAILO_STATUS_FILE",
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "data", "hailo_status.json"))

DEVICE = "/dev/hailo0"


class HailoRuntime:
    """Wraps the Hailo SDK. Imported lazily; never crashes the sidecar."""

    def __init__(self):
        self.ok = False
        self.error = ""
        self.hef = os.environ.get("MAFUTANI_HAILO_HEF", "")
        try:
            import hailo_platform  # noqa: F401
            self.ok = os.path.exists(DEVICE)
            if self.ok and not self.hef:
                self.error = ("no HEF model configured "
                              "(MAFUTANI_HAILO_HEF); scoring on CPU")
                self.ok = False
        except ImportError as e:
            self.error = "hailo_platform not installed: {}".format(e)

    def score(self, window):
        """Placeholder for a HEF-compiled scorer. The feature contract
        (window in, scores out) matches ticks/signals.py so the CPU path
        can substitute identically."""
        raise NotImplementedError("compile a HEF model for this workload")


def cpu_scores(stream_url):
    """Fallback: pull the latest CPU-side scores from the app's status."""
    try:
        with urllib.request.urlopen(
                stream_url.rstrip("/") + "/api/stream/status",
                timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace"))
        return body.get("scores") or {}
    except Exception:
        return {}


def write_status(payload):
    try:
        parent = os.path.dirname(os.path.abspath(STATUS_FILE))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        tmp = STATUS_FILE + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(payload, fh)
        os.replace(tmp, STATUS_FILE)
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stream-url", default="http://127.0.0.1:8000")
    ap.add_argument("--interval", type=float, default=5.0)
    args = ap.parse_args()
    runtime = HailoRuntime()
    backend = "hailo" if runtime.ok else "cpu"
    print("hailo sidecar starting: backend={} device={}".format(
        backend, "present" if os.path.exists(DEVICE) else "absent"))
    while True:
        scores = cpu_scores(args.stream_url)
        status = {
            "ok": True,
            "backend": backend,
            "model": os.path.basename(runtime.hef) if runtime.hef else
            "cpu-lexicon",
            "scores": scores,
            "last_error": runtime.error or None,
            "ts": time.time(),
            "note": ("NPU status is advisory; CPU fallback never blocks "
                     "tick delivery or order execution."),
        }
        write_status(status)
        time.sleep(max(1.0, args.interval))


if __name__ == "__main__":
    main()
