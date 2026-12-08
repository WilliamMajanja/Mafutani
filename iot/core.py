"""IoT security module (stdlib only)."""
from __future__ import annotations

import os
import hashlib
import hmac
import json
import time
import uuid


class IoTModule:
    def __init__(self, secret=None):
        self.secret = secret or os.environ.get("IOT_SECRET", "mafutani-iot-dev")
        self.devices = {}
        self.telemetry = {}

    def register_device(self, device_id, kind, pubkey=None, metadata=None):
        if device_id in self.devices:
            raise ValueError("device already registered")
        rec = {"id": device_id, "kind": kind, "pubkey": pubkey,
               "metadata": metadata or {}, "registered_at": int(time.time()),
               "status": "active"}
        self.devices[device_id] = rec
        return rec

    def attestation(self, device_id, nonce, signature=None):
        dev = self.devices.get(device_id)
        if not dev:
            return {"ok": False, "reason": "unknown device"}
        if signature is None or (isinstance(signature, str) and signature.strip() == ""):
            return {"ok": False, "reason": "signature required", "device": device_id,
                    "nonce": nonce, "attested_at": int(time.time())}
        # HMAC-based attestation (replace with device cert/PQC in prod)
        msg = (device_id + "|" + str(nonce)).encode()
        expected = hmac.new(self.secret.encode(), msg, hashlib.sha256).hexdigest()
        ok = hmac.compare_digest(expected, str(signature))
        return {"ok": ok, "device": device_id, "nonce": nonce,
                "attested_at": int(time.time())}

    def ingest_telemetry(self, device_id, payload, signature=None):
        dev = self.devices.get(device_id)
        if not dev:
            return {"ok": False, "reason": "unknown device"}
        # verify signature if provided
        if signature is not None:
            msg = json.dumps(payload, sort_keys=True).encode()
            expected = hmac.new(self.secret.encode(), msg, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, str(signature)):
                return {"ok": False, "reason": "bad signature"}
        tid = "tel_" + uuid.uuid4().hex[:12]
        rec = {"id": tid, "device": device_id, "payload": payload,
               "ts": int(time.time()), "verified": signature is not None}
        self.telemetry[tid] = rec
        # anchor hash for chain
        anchor = hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()
        rec["anchor"] = anchor
        return {"ok": True, "telemetry_id": tid, "anchor": anchor}

    def verify_chain_anchor(self, telemetry_id, anchor):
        rec = self.telemetry.get(telemetry_id)
        if not rec:
            return False
        expected = hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()
        # recompute without anchor field
        r2 = {k: v for k, v in rec.items() if k != "anchor"}
        expected = hashlib.sha256(json.dumps(r2, sort_keys=True).encode()).hexdigest()
        return hmac.compare_digest(expected, anchor) or rec.get("anchor") == anchor
