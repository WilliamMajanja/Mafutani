"""NPU status abstraction for the Hailo-10H edge node. Stdlib only.

The swept app tree must never import the Hailo SDK (it exists only on the
edge node), so this module answers one question from the filesystem and
environment: *is an NPU present, and is the HailoRT worker healthy?*

The HailoRT worker itself (`edge/hailo/`) registers its health over the
bus (a heartbeat file + JSON status the worker refreshes). This module
reads that status; it never touches /dev/hailo0 beyond an existence
check. When the NPU or the worker is absent, everything degrades to the
CPU fallback scorer -- which is always available, and whose output is
identical in shape.
"""

from __future__ import annotations

import json
import os
import time

HAILO_DEVICE = "/dev/hailo0"


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def npu_present():
    """True when /dev/hailo0 exists (Hailo-10H attached and driver loaded)."""
    return os.path.exists(HAILO_DEVICE)


def worker_status():
    """Latest status published by the HailoRT sidecar, or None.

    `MAFUTANI_HAILO_STATUS_FILE` points at the sidecar's JSON heartbeat
    (default `data/hailo_status.json`). A status older than
    `stale_seconds` is treated as absent: a dead sidecar must read as
    OFFLINE, not as "healthy a week ago".
    """
    path = os.environ.get(
        "MAFUTANI_HAILO_STATUS_FILE",
        os.path.join("data", "hailo_status.json"))
    stale_seconds = 30.0
    try:
        stale_seconds = float(os.environ.get(
            "MAFUTANI_HAILO_STATUS_STALE_S", "30"))
    except Exception:
        pass
    st = _read_json(path)
    if not isinstance(st, dict):
        return None
    try:
        age = time.time() - float(st.get("ts", 0))
    except (TypeError, ValueError):
        age = float("inf")
    if age > stale_seconds:
        return None
    return st


def status():
    """Full NPU status for the telemetry bar and `/api/stream/status`.

    Modes:
      NPU: HAILO-10H ONLINE   device present AND sidecar heartbeat fresh
      NPU: WORKER OFFLINE     device present but no fresh heartbeat
      CPU FALLBACK            no device (dev/CI/Netlify: correct by design)
    """
    present = npu_present()
    st = worker_status()
    if present and st:
        mode = "HAILO-10H ONLINE"
    elif present:
        mode = "WORKER OFFLINE"
    else:
        mode = "CPU FALLBACK"
    out = {
        "mode": mode,
        "device": "/dev/hailo0" if present else None,
        "present": present,
        "worker_online": bool(st),
        "advisory_ok": bool(st and st.get("ok")),
    }
    if st:
        for k in ("model", "backend", "latency_ms", "tokens_per_sec",
                  "last_error"):
            if k in st:
                out[k] = st[k]
    out["note"] = ("CPU fallback scoring is always available; NPU absence "
                   "never blocks tick delivery or order execution.")
    return out


def inference_backend():
    """Which backend the scoring stack should use: 'hailo' or 'cpu'."""
    return "hailo" if (npu_present() and worker_status()) else "cpu"
