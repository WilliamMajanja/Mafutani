"""Mafutani PiNet Cluster: SBC-first, cross-device share mining. Stdlib only.

The cluster turns the single-node PiNet capture into a many-device
mining cooperative:

  * the edge node publishes a share job derived from the current chain
    tip (`chain.shares.make_share_job`);
  * any device -- Pi Zero, Pi 5, phone, tablet, desktop -- probes nonces
    for that job and submits shares (`chain.shares.verify_share` checks
    every one with the chain's own SHAKE256 PoW, so no share can be
    faked);
  * a share that meets the block target is submitted as a real block
    through the ordinary Miner/Chain validation path;
  * capture credit is attributed per member, weighted by device class so
    clustered SBC hardware -- the cheapest, most distributed silicon --
    earns the best weight. This is the anti-GPU-farm economics: mining
    power scales with *distribution*, not capital.

Weight policy (all configurable via MAFUTANI_CLUSTER_* env vars, all
documented as incentive policy, NOT consensus):

    base class weight:  sbc 1.0 | mobile 0.6 | tablet 0.6 |
                        desktop 0.4 | other 0.25
    cluster multiplier: x1.5 for members attested into a named cluster
    duty-cycle violators: weight 0 for the current window

Guardrails (the mandate's, enforced here):
  * cluster mining is OFF unless MAFUTANI_MICROBLOCK_ENABLED=1;
  * share difficulty is clamped (chain.shares.MIN/MAX_SHARE_BITS_DELTA);
  * per-worker CPU duty cycle is capped at 80% by default
    (MAFUTANI_MICROBLOCK_DUTY, 0..0.95);
  * thermal cap: workers stop above MAFUTANI_MICROBLOCK_MAX_TEMP_C
    (default 75C) -- telemetry, not a guarantee;
  * strictly isolated from NautilusTrader live execution: this module
    has no import path to brokers/, and the execution engine status is
    reported separately in the telemetry bar.

Isolation from consensus: this registry stores shares/members in its own
SQLite file (data/cluster.db). The chain DB is touched only through the
ordinary Miner.submit path, identical to a solo miner.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import threading
import time

from chain import shares as _shares
from node import attestation as _att

CLUSTER_DB = os.environ.get("MAFUTANI_CLUSTER_DB",
                            os.path.join("data", "cluster.db"))

BASE_WEIGHTS = {"sbc": 1.0, "mobile": 0.6, "tablet": 0.6, "desktop": 0.4,
                "other": 0.25}
DEFAULT_CLUSTER_MULTIPLIER = 1.5
DEFAULT_DUTY_CYCLE = 0.8
DEFAULT_MAX_TEMP_C = 75.0
MAX_MEMBERS = 128

# Hardware reward multipliers (incentive policy, NOT consensus). The
# ladder the user asked for: Raspberry Pi + AI hat > Pi + SSD > hatless
# Pi > other SBCs >> GPU mini-PCs / Mac minis. All env-configurable.
DEFAULT_HAT_MULTIPLIER = 2.0          # Hailo/AI hat on a Raspberry Pi
DEFAULT_SSD_MULTIPLIER = 1.5          # NVMe/SATA SSD storage
DEFAULT_NON_RPI_SBC_WEIGHT = 0.6      # other SBCs below Raspberry Pi
DEFAULT_GPU_DESKTOP_WEIGHT = 0.15     # mini PC / desktop with a GPU
DEFAULT_APPLE_WEIGHT = 0.2            # Mac mini / Apple silicon


def _env_float(name, default):
    try:
        return float(os.environ.get(name, str(default)))
    except Exception:
        return default


def enabled():
    """Cluster mining is off unless explicitly enabled by the operator."""
    return os.environ.get("MAFUTANI_MICROBLOCK_ENABLED", "0") == "1"


def base_weight(device_class):
    return float(BASE_WEIGHTS.get(device_class, 0.25))


def _attestation_of(member):
    """The member's attestation dict (JSON stored at enroll time)."""
    raw = member.get("attestation") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}
    return raw if isinstance(raw, dict) else {}


def member_weight(member, duty_ok=True):
    """Effective capture-credit weight for one member.

    Ladder (all policy, env-configurable):
      Raspberry Pi + AI hat : sbc 1.0 x hat x cluster
      Raspberry Pi + SSD    : sbc 1.0 x ssd x cluster
      hatless Raspberry Pi  : sbc 1.0 x cluster
      other SBC             : 0.6  x cluster
      mobile / tablet       : 0.6  x cluster
      desktop               : 0.4  x cluster
      desktop + GPU         : 0.15 (meager; GPU mining is disincentivized)
      Apple silicon (Mac)   : 0.2  (low)
      other                 : 0.25 x cluster
    Duty/thermal violators are weighted 0 for the window.
    """
    if not duty_ok:
        return 0.0
    att = _attestation_of(member)
    cls = member.get("device_class")
    w = base_weight(cls)
    if cls == "sbc":
        if not _att.is_raspberry_pi(att):
            w = _env_float("MAFUTANI_NON_RPI_SBC_WEIGHT",
                           DEFAULT_NON_RPI_SBC_WEIGHT)
        else:
            if att.get("hailo"):
                w *= _env_float("MAFUTANI_HAT_MULTIPLIER",
                                DEFAULT_HAT_MULTIPLIER)
            if att.get("storage") in ("nvme", "ssd"):
                w *= _env_float("MAFUTANI_SSD_MULTIPLIER",
                                DEFAULT_SSD_MULTIPLIER)
    elif cls == "desktop":
        if att.get("gpu"):
            w = _env_float("MAFUTANI_GPU_DESKTOP_WEIGHT",
                           DEFAULT_GPU_DESKTOP_WEIGHT)
        elif att.get("apple"):
            w = _env_float("MAFUTANI_APPLE_WEIGHT",
                           DEFAULT_APPLE_WEIGHT)
    if member.get("cluster_id"):
        w *= _env_float("MAFUTANI_CLUSTER_MULTIPLIER",
                        DEFAULT_CLUSTER_MULTIPLIER)
    return round(w, 4)


def reward_matrix():
    """The full machine -> reward ladder, for users and operators. This
    is what `/api/node/cluster/rewards` publishes."""
    return {
        "class_weights": dict(BASE_WEIGHTS),
        "hardware_multipliers": {
            "hat": _env_float("MAFUTANI_HAT_MULTIPLIER",
                              DEFAULT_HAT_MULTIPLIER),
            "ssd": _env_float("MAFUTANI_SSD_MULTIPLIER",
                              DEFAULT_SSD_MULTIPLIER),
            "cluster": _env_float("MAFUTANI_CLUSTER_MULTIPLIER",
                                  DEFAULT_CLUSTER_MULTIPLIER),
        },
        "ladder": [
            {"machine": "Raspberry Pi + AI hat (Hailo)",
             "weight": round(BASE_WEIGHTS["sbc"] *
                             _env_float("MAFUTANI_HAT_MULTIPLIER",
                                        DEFAULT_HAT_MULTIPLIER) *
                             _env_float("MAFUTANI_CLUSTER_MULTIPLIER",
                                        DEFAULT_CLUSTER_MULTIPLIER), 4),
             "tier": "highest"},
            {"machine": "Raspberry Pi + SSD/NVMe",
             "weight": round(BASE_WEIGHTS["sbc"] *
                             _env_float("MAFUTANI_SSD_MULTIPLIER",
                                        DEFAULT_SSD_MULTIPLIER) *
                             _env_float("MAFUTANI_CLUSTER_MULTIPLIER",
                                        DEFAULT_CLUSTER_MULTIPLIER), 4),
             "tier": "high"},
            {"machine": "hatless Raspberry Pi",
             "weight": round(BASE_WEIGHTS["sbc"] *
                             _env_float("MAFUTANI_CLUSTER_MULTIPLIER",
                                        DEFAULT_CLUSTER_MULTIPLIER), 4),
             "tier": "high"},
            {"machine": "other SBC",
             "weight": round(_env_float("MAFUTANI_NON_RPI_SBC_WEIGHT",
                                        DEFAULT_NON_RPI_SBC_WEIGHT) *
                             _env_float("MAFUTANI_CLUSTER_MULTIPLIER",
                                        DEFAULT_CLUSTER_MULTIPLIER), 4),
             "tier": "mid"},
            {"machine": "mobile / tablet",
             "weight": round(BASE_WEIGHTS["mobile"] *
                             _env_float("MAFUTANI_CLUSTER_MULTIPLIER",
                                        DEFAULT_CLUSTER_MULTIPLIER), 4),
             "tier": "mid"},
            {"machine": "desktop",
             "weight": round(BASE_WEIGHTS["desktop"] *
                             _env_float("MAFUTANI_CLUSTER_MULTIPLIER",
                                        DEFAULT_CLUSTER_MULTIPLIER), 4),
             "tier": "low"},
            {"machine": "Apple silicon (Mac mini)",
             "weight": _env_float("MAFUTANI_APPLE_WEIGHT",
                                  DEFAULT_APPLE_WEIGHT),
             "tier": "low"},
            {"machine": "mini PC / desktop with GPU",
             "weight": _env_float("MAFUTANI_GPU_DESKTOP_WEIGHT",
                                  DEFAULT_GPU_DESKTOP_WEIGHT),
             "tier": "meager"},
            {"machine": "unclassified",
             "weight": BASE_WEIGHTS["other"],
             "tier": "meager"},
        ],
        "note": ("Hardware reward weights are incentive policy for "
                 "capture-credit attribution, NOT consensus security. "
                 "Attestation is a best-effort fingerprint (spoofable "
                 "in principle); chain security comes from the SHAKE256 "
                 "PoW itself. Weights change per operator policy via "
                 "MAFUTANI_* env vars."),
    }


def constant_time_eq(a, b):
    return hmac.compare_digest(str(a or "").encode("utf-8"),
                               str(b or "").encode("utf-8"))


class ClusterRegistry:
    """Members, jobs and share ledger for the PiNet Cluster."""

    def __init__(self, db_path=None):
        self.db_path = str(db_path or CLUSTER_DB)
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        # RLock, not Lock: several public methods hold the lock while
        # calling other lock-taking methods (enroll -> member, report ->
        # member); a plain Lock deadlocks on that path.
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS members ("
            " id TEXT PRIMARY KEY, name TEXT NOT NULL,"
            " device_class TEXT NOT NULL, cluster_id TEXT,"
            " joined INTEGER NOT NULL, last_seen INTEGER NOT NULL,"
            " duty_ok INTEGER NOT NULL DEFAULT 1,"
            " attestation TEXT NOT NULL DEFAULT '{}')")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS shares ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " job_id TEXT NOT NULL, member_id TEXT NOT NULL,"
            " nonce INTEGER NOT NULL, share_bits INTEGER NOT NULL,"
            " block_solution INTEGER NOT NULL DEFAULT 0,"
            " weight REAL NOT NULL, ts INTEGER NOT NULL)")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS jobs ("
            " job_id TEXT PRIMARY KEY, height INTEGER NOT NULL,"
            " block_bits INTEGER NOT NULL, share_bits INTEGER NOT NULL,"
            " header_hex TEXT NOT NULL, expires_ts INTEGER NOT NULL)")
        # Onboarding: one-time invite tokens redeem into a per-member
        # bearer token, so members never share a global secret and an
        # operator can revoke one Pi without touching the rest.
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS invites ("
            " token_hash TEXT PRIMARY KEY, cluster_id TEXT NOT NULL,"
            " max_uses INTEGER NOT NULL DEFAULT 1, used INTEGER NOT NULL"
            " DEFAULT 0, expires_ts INTEGER NOT NULL,"
            " created_by TEXT NOT NULL DEFAULT '',"
            " created_ts INTEGER NOT NULL)")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS member_tokens ("
            " member_id TEXT PRIMARY KEY,"
            " token_hash TEXT NOT NULL, created_ts INTEGER NOT NULL)")
        # Device -> account linking (authenticated enroll): lets a
        # user's earnings view include their devices' capture credit.
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS member_users ("
            " member_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL,"
            " linked_ts INTEGER NOT NULL)")
        self._conn.commit()
        self._job = None
        self._miner = None
        self._miner_addr = os.environ.get("MAFUTANI_CLUSTER_MINER_ADDRESS", "")
        self._thread_miners = {}
        self._started_at = time.time()
        self._running = False

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    # -- members -------------------------------------------------------------
    def enroll(self, name, device_class=None, cluster_id="", attestation=None,
               user_id=None):
        """Register (or re-touch) a member. Returns (member_id, row).
        When `user_id` is given (authenticated enroll), the member is
        linked to that account so its capture credit shows in the
        user's earnings view."""
        import uuid as _uuid
        att = attestation or {}
        cls = device_class or _att.classify(att)
        member_id = str(att.get("member_id") or _uuid.uuid4().hex[:16])
        name = str(name or "device")[:64]
        cluster_id = str(cluster_id or "")[:64]
        now = int(time.time())
        with self._lock:
            cur = self._conn.execute(
                "SELECT COUNT(*) FROM members").fetchone()
            existing = self._conn.execute(
                "SELECT id FROM members WHERE id = ?",
                (member_id,)).fetchone()
            if existing is None and int(cur[0]) >= MAX_MEMBERS:
                raise ClusterLimitError(
                    "cluster member limit ({}) reached".format(MAX_MEMBERS))
            self._conn.execute(
                "INSERT INTO members (id, name, device_class, cluster_id,"
                " joined, last_seen, duty_ok, attestation)"
                " VALUES (?, ?, ?, ?, ?, ?, 1, ?)"
                " ON CONFLICT(id) DO UPDATE SET"
                " name = excluded.name,"
                " device_class = excluded.device_class,"
                " cluster_id = excluded.cluster_id,"
                " last_seen = excluded.last_seen",
                (member_id, name, cls, cluster_id, now, now,
                 json.dumps(att)))
            if user_id:
                self._conn.execute(
                    "INSERT INTO member_users (member_id, user_id,"
                    " linked_ts) VALUES (?,?,?)"
                    " ON CONFLICT(member_id) DO UPDATE SET"
                    " user_id = excluded.user_id,"
                    " linked_ts = excluded.linked_ts",
                    (member_id, int(user_id), now))
            self._conn.commit()
            return member_id, self.member(member_id)

    def member_ids_for_user(self, user_id):
        with self._lock:
            rows = self._conn.execute(
                "SELECT member_id FROM member_users WHERE user_id = ?",
                (int(user_id),)).fetchall()
        return {str(r["member_id"]) for r in rows}

    def member(self, member_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM members WHERE id = ?",
                (member_id,)).fetchone()
            return dict(row) if row else None

    def members(self):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM members ORDER BY last_seen DESC"
                " LIMIT 200").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["weight"] = member_weight(d, duty_ok=bool(d["duty_ok"]))
            d["device_class_label"] = _att.class_label(
                d["device_class"])
            d["class_weights"] = {
                "sbc": BASE_WEIGHTS["sbc"], "mobile": BASE_WEIGHTS["mobile"],
                "tablet": BASE_WEIGHTS["tablet"],
                "desktop": BASE_WEIGHTS["desktop"]}
            out.append(d)
        return out

    def report(self, member_id, telemetry):
        """Worker heartbeat: duty/temp/rounds. Returns updated member or
        None when unknown."""
        tel = telemetry or {}
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
            if row is None:
                return None
            duty = float(tel.get("duty_cycle")
                         or _env_float("MAFUTANI_MICROBLOCK_DUTY",
                                       DEFAULT_DUTY_CYCLE))
            duty_ok = 1 if duty <= _env_float("MAFUTANI_MICROBLOCK_DUTY",
                                              DEFAULT_DUTY_CYCLE) + 0.05 \
                else 0
            temp = float(tel.get("temp_c") or 0.0)
            if temp and temp > _env_float("MAFUTANI_MICROBLOCK_MAX_TEMP_C",
                                          DEFAULT_MAX_TEMP_C):
                duty_ok = 0
            self._conn.execute(
                "UPDATE members SET last_seen = ?, duty_ok = ? WHERE id = ?",
                (int(time.time()), duty_ok, member_id))
            self._conn.commit()
            return self.member(member_id)

    # -- jobs ------------------------------------------------------------
    def set_miner(self, miner):
        """Attach the cluster's Miner (wallet = reward address). Used by
        tests and operators with an explicit Miner instance."""
        self._miner = miner

    def _current_miner(self):
        """A Miner usable from THIS thread.

        The chain's SQLite connection is thread-bound, so the configured
        reward address gets one Miner per calling thread; an explicitly
        set Miner (tests) is returned as-is."""
        if self._miner is not None:
            return self._miner
        if not self._miner_addr:
            return None
        tid = threading.get_ident()
        if self._thread_miners.get(tid) is None:
            from chain.miner import Miner
            self._thread_miners[tid] = Miner(address=self._miner_addr)
        return self._thread_miners[tid]

    def publish_job(self, share_bits_delta=_shares.DEFAULT_SHARE_BITS_DELTA):
        """(Re)publish the share job from the current tip. Idempotent for
        the same tip within the TTL."""
        now = int(time.time())
        with self._lock:
            if self._job and self._job.get("expires_ts", 0) > now:
                return dict(self._job)
            miner = self._current_miner()
            if miner is None:
                raise ClusterLimitError("no cluster miner configured")
            job = _shares.make_share_job(miner,
                                         share_bits_delta=share_bits_delta)
            self._conn.execute(
                "INSERT OR REPLACE INTO jobs (job_id, height, block_bits,"
                " share_bits, header_hex, expires_ts) VALUES (?,?,?,?,?,?)",
                (job["job_id"], job["height"], job["block_bits"],
                 job["share_bits"], job["header_hex"], job["expires_ts"]))
            self._conn.commit()
            self._job = job
            return dict(job)

    def current_job(self):
        with self._lock:
            if self._job and self._job.get("expires_ts", 0) > int(time.time()):
                return dict(self._job)
            self._job = None
            return None

    # -- shares --------------------------------------------------------------
    def submit_share(self, job_id, member_id, nonce, client=None):
        """Verify and record a share. Never mints; a block-grade share is
        handed to the Miner for normal submission."""
        job = self.current_job()
        if job is None:
            job = self._load_job(job_id)
        if job is None:
            return {"ok": False, "reason": "job expired or unknown"}
        verdict = _shares.verify_share(job, nonce)
        if not verdict.get("ok"):
            verdict["job_id"] = job_id
            return verdict
        member = self.member(member_id)
        if member is None:
            return {"ok": False, "reason": "unknown member",
                    "job_id": job_id}
        weight = member_weight(member, duty_ok=bool(member.get("duty_ok")))
        with self._lock:
            self._conn.execute(
                "INSERT INTO shares (job_id, member_id, nonce, share_bits,"
                " block_solution, weight, ts) VALUES (?,?,?,?,?,?,?)",
                (job_id, member_id, int(nonce), int(job["share_bits"]),
                 1 if verdict.get("block_solution") else 0, weight,
                 int(time.time())))
            self._conn.commit()
        out = {"ok": True, "job_id": job_id, "member_id": member_id,
               "nonce": int(nonce), "share_bits": int(job["share_bits"]),
               "weight": weight, "block_solution":
                   verdict.get("block_solution", False),
               "class": member.get("device_class")}
        if verdict.get("block_solution"):
            with self._lock:
                miner = self._current_miner()
            if miner is not None:
                # A share that solves the block: submit through the normal
                # chain path. Failure here is reported, never suppressed.
                try:
                    res = _shares.submit_block_solution(job, nonce, miner)
                    out["block_submit"] = res
                except Exception as e:
                    out["block_submit"] = {"ok": False, "reason": str(e)}
        return out

    def _load_job(self, job_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        if d.get("expires_ts", 0) <= int(time.time()):
            return None
        return d

    def shares(self, limit=200):
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.*, m.device_class, m.name FROM shares s"
                " LEFT JOIN members m ON m.id = s.member_id"
                " ORDER BY s.id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def credit(self):
        """Capture credit per member: sum(weight) of their verified
        shares, plus per-class totals. This is what block-reward
        attribution is computed from. Capped so the status payload
        stays bounded as the share ledger grows."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT member_id, SUM(weight) AS credit, COUNT(*) AS n"
                " FROM shares GROUP BY member_id ORDER BY credit DESC"
                " LIMIT 200").fetchall()
            by_class = self._conn.execute(
                "SELECT m.device_class, SUM(s.weight) AS credit,"
                " COUNT(*) AS n FROM shares s"
                " JOIN members m ON m.id = s.member_id"
                " GROUP BY m.device_class").fetchall()
        members = {m["id"]: m for m in self.members()}
        per_member = []
        for r in rows:
            d = dict(r)
            d["member"] = members.get(d["member_id"]) or {}
            d["weight"] = member_weight(members.get(d["member_id"]) or {},
                                        duty_ok=True)
            per_member.append(d)
        return {"members": per_member,
                "classes": [dict(r) for r in by_class]}

    # -- onboarding: invites & per-member tokens ---------------------------
    @staticmethod
    def _hash_secret(secret):
        return hashlib.sha256(str(secret).encode("utf-8")).hexdigest()

    def create_invite(self, cluster_id="", max_uses=1, ttl_s=86400,
                      created_by=""):
        """Issue a one-time invite token. The plaintext token is returned
        exactly once; only its hash is stored, so a leaked database file
        cannot mint members."""
        import secrets as _secrets
        token = _secrets.token_urlsafe(24)
        expires = int(time.time()) + max(60, int(ttl_s))
        with self._lock:
            self._conn.execute(
                "INSERT INTO invites (token_hash, cluster_id, max_uses,"
                " used, expires_ts, created_by, created_ts)"
                " VALUES (?,?,?,0,?,?,?)",
                (self._hash_secret(token), str(cluster_id or ""),
                 max(1, int(max_uses)), expires, str(created_by),
                 int(time.time())))
            self._conn.commit()
        return {"invite_token": token,
                "cluster_id": str(cluster_id or ""),
                "max_uses": max(1, int(max_uses)),
                "expires_ts": expires}

    def redeem_invite(self, invite_token, name="device", attestation=None,
                      member_id=None):
        """Exchange an invite token for cluster membership + a per-member
        bearer token. Returns (member_id, member_token, member_row) or
        raises ClusterLimitError. Constant-time token comparison."""
        token = str(invite_token or "")
        th = self._hash_secret(token)
        now = int(time.time())
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM invites WHERE token_hash = ?",
                (th,)).fetchone()
            if row is None:
                raise ClusterLimitError("unknown invite token")
            d = dict(row)
            if d["expires_ts"] <= now:
                raise ClusterLimitError("invite expired")
            if d["used"] >= d["max_uses"]:
                raise ClusterLimitError("invite exhausted")
        att = attestation or {}
        att = dict(att)
        if member_id:
            att["member_id"] = member_id
        mid, member = self.enroll(name, cluster_id=d["cluster_id"],
                                  attestation=att)
        member_token = __import__("secrets").token_urlsafe(32)
        with self._lock:
            self._conn.execute(
                "UPDATE invites SET used = used + 1 WHERE token_hash = ?",
                (th,))
            self._conn.execute(
                "INSERT INTO member_tokens (member_id, token_hash,"
                " created_ts) VALUES (?,?,?)"
                " ON CONFLICT(member_id) DO UPDATE SET"
                " token_hash = excluded.token_hash,"
                " created_ts = excluded.created_ts",
                (mid, self._hash_secret(member_token), now))
            self._conn.commit()
        return mid, member_token, member

    def verify_member_token(self, member_id, token):
        """Constant-time check of a member's bearer token. Returns True
        only for an existing member whose token matches."""
        if not member_id or not token:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT token_hash FROM member_tokens WHERE member_id = ?",
                (str(member_id),)).fetchone()
        if row is None:
            return False
        return constant_time_eq(row["token_hash"],
                                self._hash_secret(str(token)))

    def revoke_member_token(self, member_id):
        with self._lock:
            self._conn.execute(
                "DELETE FROM member_tokens WHERE member_id = ?",
                (str(member_id),))
            self._conn.commit()
        return True

    def invites(self, limit=50):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM invites ORDER BY created_ts DESC LIMIT ?",
                (int(limit),)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.pop("token_hash", None)  # never disclose hashes either
            d["active"] = d["used"] < d["max_uses"] and \
                d["expires_ts"] > int(time.time())
            out.append(d)
        return out

    # -- status --------------------------------------------------------------
    def status(self):
        job = self.current_job()
        members = self.members()
        for m in members:
            att = _attestation_of(m)
            m["hardware"] = {
                "hailo": bool(att.get("hailo")),
                "storage": att.get("storage"),
                "gpu": bool(att.get("gpu")),
                "apple": bool(att.get("apple")),
                "raspberry_pi": _att.is_raspberry_pi(att),
            }
        return {
            "enabled": enabled(),
            "running": self._running,
            "uptime_s": int(time.time() - self._started_at),
            "members": len(members),
            "members_online": sum(1 for m in members
                                  if int(time.time()) -
                                  int(m["last_seen"]) < 120),
            "sbc_members": sum(1 for m in members
                               if m["device_class"] == "sbc"),
            "members_detail": members[:50],
            "job": job,
            "share_target_note": _shares.share_target_note(job)
            if job else None,
            "credit": self.credit(),
            "reward_matrix": reward_matrix(),
            "policy": {
                "base_weights": dict(BASE_WEIGHTS),
                "cluster_multiplier": _env_float(
                    "MAFUTANI_CLUSTER_MULTIPLIER",
                    DEFAULT_CLUSTER_MULTIPLIER),
                "duty_cycle_cap": _env_float("MAFUTANI_MICROBLOCK_DUTY",
                                             DEFAULT_DUTY_CYCLE),
                "max_temp_c": _env_float(
                    "MAFUTANI_MICROBLOCK_MAX_TEMP_C",
                    DEFAULT_MAX_TEMP_C),
                "note": ("Weights are incentive policy for capture-credit "
                         "attribution. NOT consensus security: attestation "
                         "is a best-effort device fingerprint and can be "
                         "spoofed by a determined operator. Chain security "
                         "comes from the SHAKE256 PoW itself."),
            },
            "disclaimer": ("Experimental/unaudited. No guaranteed value, "
                           "liquidity, or settlement. Reward attribution is "
                           "off-chain bookkeeping; block rewards follow "
                           "consensus rules exactly."),
        }

    def start(self):
        self._running = True
        return self.status()

    def stop(self):
        self._running = False
        return self.status()


class ClusterLimitError(Exception):
    pass


# ---------------------------------------------------------------- singleton

_REGISTRY = None
_REGISTRY_LOCK = threading.Lock()


def get_registry():
    global _REGISTRY
    with _REGISTRY_LOCK:
        if _REGISTRY is None:
            # The registry reads MAFUTANI_CLUSTER_MINER_ADDRESS itself and
            # builds per-thread Miners (the chain's SQLite connection is
            # thread-bound), so no wiring happens here.
            _REGISTRY = ClusterRegistry()
        return _REGISTRY
