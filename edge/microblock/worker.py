"""Mafutani PiNet Cluster worker — Raspberry Pi Zero micro-block miner.

Runs headless on a Pi Zero (~512MB RAM) under systemd. stdlib-only by
design: the Pi Zero runs NO heavy build daemons, NO inference models, NO
database — just this one file, Python, and the network.

Loop:
    1. enroll this device with the cluster edge node (device attestation
       -> SBC class -> SBC-first reward weight);
    2. fetch the current share job (chain tip header + clamped share
       difficulty);
    3. mine bounded rounds of SHAKE256 nonces (the chain's own PoW);
    4. submit any share found; the edge verifies server-side and records
       cluster-weighted credit;
    5. report telemetry (hashrate, duty cycle, temperature, uptime);
    6. sleep, honoring the duty-cycle cap (default <= 80%) and thermal
       cap so the Zero never throttles and never cooks itself.

Strictly isolated from NautilusTrader live execution: this worker has no
import path to brokers/, talks only to /api/node/cluster/*, and is
disabled unless MAFUTANI_MICROBLOCK_ENABLED=1 on the EDGE (the worker
additionally requires MAFUTANI_MICROBLOCK_ENABLED=1 locally).

Usage:
    MAFUTANI_CLUSTER_URL=https://edge.mafutani.org \
    MAFUTANI_CLUSTER_TOKEN=<shared secret> \
    MAFUTANI_MICROBLOCK_ENABLED=1 \
    python3 edge/microblock/worker.py
"""

import hashlib
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request

EDGE_URL = os.environ.get("MAFUTANI_CLUSTER_URL", "").rstrip("/")
TOKEN = os.environ.get("MAFUTANI_CLUSTER_TOKEN", "")
INVITE_TOKEN = os.environ.get("MAFUTANI_CLUSTER_INVITE", "")
MEMBER_ID_FILE = os.environ.get(
    "MAFUTANI_MICROBLOCK_MEMBER_ID_FILE", "data/microblock_member_id.json")
MEMBER_TOKEN_FILE = os.environ.get(
    "MAFUTANI_MICROBLOCK_MEMBER_TOKEN_FILE", "data/microblock_member_token")

DUTY_CYCLE = 0.8          # hard default cap; env overrides within 0..0.85
MAX_TEMP_C = 75.0
ROUND_NONCES = 20000
JOB_POLL_S = 20.0


def _env_float(name, default, lo, hi):
    try:
        v = float(os.environ.get(name, str(default)))
    except Exception:
        v = default
    return max(lo, min(hi, v))


def read_temp_c():
    """CPU temperature in C, or 0.0 when unavailable."""
    for path in ("/sys/class/thermal/thermal_zone0/temp",):
        try:
            with open(path) as fh:
                return float(fh.read().strip()) / 1000.0
        except Exception:
            continue
    return 0.0


def read_member_token():
    try:
        with open(MEMBER_TOKEN_FILE) as fh:
            return fh.read().strip()
    except Exception:
        return ""


def save_member_token(token):
    try:
        parent = os.path.dirname(os.path.abspath(MEMBER_TOKEN_FILE))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        with open(MEMBER_TOKEN_FILE, "w") as fh:
            fh.write(str(token))
        try:
            os.chmod(MEMBER_TOKEN_FILE, 0o600)
        except Exception:
            pass
    except Exception:
        pass


def http_json(method, path, payload=None, member_id=None):
    """One JSON round trip to the cluster edge. Returns (status, dict).

    Auth, in order: per-member bearer token (from onboarding) when a
    member id is known, else the operator's shared cluster secret.
    """
    url = EDGE_URL + path
    data = None
    req = urllib.request.Request(url, method=method)
    if member_id and read_member_token():
        req.add_header("X-Member-Id", str(member_id))
        req.add_header("X-Member-Token", read_member_token())
    elif TOKEN:
        req.add_header("X-Mafutani-Token", TOKEN)
    if payload is not None:
        req.add_header("Content-Type", "application/json")
        data = json.dumps(payload).encode("utf-8")
    try:
        with urllib.request.urlopen(req, data=data, timeout=15) as resp:
            body = resp.read().decode("utf-8", "replace")
        return resp.status if False else 200, (json.loads(body)
                                               if body else {})
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return e.code, {}
    except (urllib.error.URLError, OSError) as e:
        return 0, {"error": str(e)}


def device_attestation():
    """Best-effort local evidence (see node/attestation.py on the edge,
    which classifies it; here we only gather the raw fields, including
    the hardware reward signals: Hailo hat presence and storage class)."""
    import platform
    machine = (platform.machine() or "").lower()
    model = ""
    try:
        with open("/proc/device-tree/model", "rb") as fh:
            model = fh.read(256).decode("utf-8", "replace").strip("\x00 ")
    except Exception:
        pass
    return {"machine": machine, "device_tree_model": model,
            "thermal_zones": ["cpu-thermal"] if read_temp_c() > 0 else [],
            "mem_bytes": _mem_bytes(),
            "hostname": (platform.node() or "")[:64],
            "hailo": os.path.exists("/dev/hailo0"),
            "storage": _storage_type()}


def _storage_type():
    """Root device class: nvme/ssd/sd-card/unknown (reward matrix)."""
    try:
        root_dev = ""
        with open("/proc/mounts") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "/":
                    root_dev = parts[0]
                    break
        base = os.path.basename(root_dev).lower()
        if "nvme" in base:
            return "nvme"
        if "mmcblk" in base:
            return "sd-card"
        if base.startswith(("sd", "vd", "hd", "xvd")):
            name = base.rstrip("0123456789")
            try:
                with open("/sys/block/{}/queue/rotational".format(name)) \
                        as fh:
                    return "ssd" if fh.read().strip() == "0" else "sata"
            except Exception:
                return "sata"
        return "unknown"
    except Exception:
        return "unknown"


def _mem_bytes():
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except Exception:
        pass
    return 0


def member_id():
    """Persist this device's cluster member id across reboots."""
    try:
        with open(MEMBER_ID_FILE) as fh:
            return str(json.load(fh).get("member_id") or "")
    except Exception:
        return ""


def save_member_id(mid):
    try:
        parent = os.path.dirname(os.path.abspath(MEMBER_ID_FILE))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        with open(MEMBER_ID_FILE, "w") as fh:
            json.dump({"member_id": str(mid)}, fh)
    except Exception:
        pass


def redeem_invite():
    """Onboarding: exchange a one-time invite token for a per-member
    bearer token. Returns (member_id, ok) -- the member token is stored
    to MEMBER_TOKEN_FILE (mode 600)."""
    payload = {"invite_token": INVITE_TOKEN,
               "name": os.environ.get("MAFUTANI_MICROBLOCK_NAME",
                                      "pizero"),
               "attestation": device_attestation()}
    mid = member_id()
    if mid:
        payload["member_id"] = mid
    status, body = http_json("POST", "/api/node/cluster/redeem", payload)
    if status == 200 and body.get("ok"):
        save_member_id(body.get("member_id") or mid or "")
        if body.get("member_token"):
            save_member_token(body["member_token"])
        return body.get("member_id") or mid, True
    print("invite redemption failed: {} {}".format(
        status, body.get("error", "")), file=sys.stderr)
    return mid, False


def enroll():
    """Enroll (or re-enroll) with the edge via the shared cluster secret
    (legacy path for operators); returns the member id or ''."""
    mid = member_id()
    payload = {"name": os.environ.get("MAFUTANI_MICROBLOCK_NAME", "pizero"),
               "cluster_id": os.environ.get("MAFUTANI_CLUSTER_ID", ""),
               "attestation": device_attestation()}
    if mid:
        payload["attestation"]["member_id"] = mid
    status, body = http_json("POST", "/api/node/cluster/enroll", payload)
    if status == 200 and body.get("ok"):
        save_member_id(body.get("member_id") or mid or "")
        return body.get("member_id") or mid or ""
    return mid


def fetch_job(mid):
    status, body = http_json("GET", "/api/node/cluster/job", member_id=mid)
    if status == 200 and body.get("ok"):
        return body.get("job")
    return None


def mine_round(job, start_nonce, rounds, deadline):
    """Bounded nonce search against the job header. Returns
    (last_nonce, found_nonce_or_None, hashes_done)."""
    header = bytes.fromhex(job["header_hex"])
    share_target = _target_for(job["share_bits"])
    nonce = int(start_nonce)
    limit = nonce + int(rounds)
    hashes = 0
    found = None
    while nonce < limit and time.monotonic() < deadline:
        h = hashlib.shake_256()
        h.update(header)
        h.update(struct.pack(">Q", nonce & 0xFFFFFFFFFFFFFFFF))
        if int.from_bytes(h.digest(32), "big") < share_target:
            found = nonce
            break
        nonce += 1
        hashes += 1
    return nonce, found, hashes


def _target_for(bits):
    return (1 << (256 - max(1, min(248, int(bits))))) - 1


def submit_share(job, mid, nonce):
    status, body = http_json("POST", "/api/node/cluster/share", {
        "job_id": job["job_id"], "member_id": mid, "nonce": int(nonce)},
        member_id=mid)
    return status == 200 and body.get("ok"), body


def report(mid, telemetry):
    return http_json("POST", "/api/node/cluster/report", {
        "member_id": mid, "telemetry": telemetry}, member_id=mid)


def main():
    if not EDGE_URL:
        print("MAFUTANI_CLUSTER_URL is required (e.g. "
              "https://edge.tailxxxx.ts.net or https://edge.mafutani.org)",
              file=sys.stderr)
        sys.exit(1)
    if not (INVITE_TOKEN or TOKEN):
        print("MAFUTANI_CLUSTER_INVITE (onboarding) or "
              "MAFUTANI_CLUSTER_TOKEN (operator) is required",
              file=sys.stderr)
        sys.exit(1)
    if os.environ.get("MAFUTANI_MICROBLOCK_ENABLED", "0") != "1":
        print("microblock mining disabled (MAFUTANI_MICROBLOCK_ENABLED=1)",
              file=sys.stderr)
        sys.exit(1)
    duty = _env_float("MAFUTANI_MICROBLOCK_DUTY", DUTY_CYCLE, 0.05, 0.85)
    max_temp = _env_float("MAFUTANI_MICROBLOCK_MAX_TEMP_C", MAX_TEMP_C,
                          40.0, 95.0)
    print("pizero microblock worker starting: duty<={:.0%} max_temp={}C"
          .format(duty, max_temp))
    mid = member_id()
    if INVITE_TOKEN and not read_member_token():
        mid, ok = redeem_invite()
        if not ok and not mid:
            print("onboarding failed; check the invite token and the "
                  "edge URL", file=sys.stderr)
            sys.exit(1)
    elif not mid:
        mid = enroll()
    if not mid:
        print("enrollment failed; the edge must be running with the "
              "cluster enabled", file=sys.stderr)
        sys.exit(1)
    auth_kind = "member-token" if read_member_token() else \
        ("cluster-secret" if TOKEN else "none")
    print("enrolled as member {} (auth: {})".format(mid, auth_kind))
    last_nonce = 0
    last_job_poll = 0.0
    job = None
    found = submitted = hashes_done = 0
    rounds_run = 0
    while True:
        t0 = time.monotonic()
        temp = read_temp_c()
        if temp > max_temp:
            print("thermal cap hit ({:.1f}C > {:.1f}C); idle cycle"
                  .format(temp, max_temp))
            time.sleep(15)
            report(mid, {"duty_cycle": duty, "temp_c": temp,
                         "hashrate": 0.0, "thermal_throttled": True})
            continue
        if job is None or time.monotonic() - last_job_poll > JOB_POLL_S:
            job = fetch_job(mid)
            last_job_poll = time.monotonic()
            last_nonce = 0
        if job is None:
            time.sleep(10)
            continue
        # Duty-cycle pacing: mine for `duty` of each second, then idle.
        budget = 1.0 * duty
        deadline = time.monotonic() + budget
        nonce, hit, hashes = mine_round(job, last_nonce, ROUND_NONCES,
                                        deadline)
        last_nonce = nonce + 1
        hashes_done += hashes
        rounds_run += 1
        elapsed = time.monotonic() - t0
        if hit is not None:
            found += 1
            ok, body = submit_share(job, mid, hit)
            if ok:
                submitted += 1
                if body.get("block_solution"):
                    print("BLOCK SOLUTION found and submitted via cluster")
            else:
                print("share refused: {}".format(body.get("reason")))
        # Telemetry every ~10 rounds.
        if rounds_run % 10 == 0:
            hashrate = hashes_done / max(elapsed, 0.001)
            report(mid, {"duty_cycle": duty, "temp_c": temp,
                         "hashrate": round(hashrate, 1),
                         "found": found, "submitted": submitted,
                         "uptime_s": int(time.monotonic()),
                         "rounds": rounds_run})
            hashes_done = 0
        # Sleep the complement of the duty budget.
        idle = max(0.0, 1.0 - elapsed)
        if idle > 0:
            time.sleep(idle)


if __name__ == "__main__":
    main()
