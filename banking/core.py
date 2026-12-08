"""Banking module: tenants, RBAC, audit, compliance, reconciliation (stdlib)."""
from __future__ import annotations

from collections import deque
import json
import time
import uuid


ROLES = ("viewer", "operator", "approver", "admin", "auditor", "compliance")


class BankingModule:
    def __init__(self):
        self.tenants = {}
        self.audit = deque(maxlen=10000)  # bound to avoid unbounded memory growth
        self.reconciliations = {}

    def create_tenant(self, name, tier="standard", country=None):
        tid = "ten_" + uuid.uuid4().hex[:12]
        rec = {"id": tid, "name": name, "tier": tier, "country": country,
               "created_at": int(time.time()), "status": "active"}
        self.tenants[tid] = rec
        self.audit_log("tenant_created", {"tenant": tid, "name": name})
        return rec

    def audit_log(self, action, details=None, actor=None, tenant=None):
        entry = {"id": "aud_" + uuid.uuid4().hex[:12], "ts": int(time.time()),
                 "action": action, "details": details or {}, "actor": actor,
                 "tenant": tenant}
        self.audit.append(entry)
        return entry

    def compliance_check(self, tenant_id, kind, payload):
        # Basic KYC/AML/sanctions screening hook (plumbing only).
        result = {"tenant": tenant_id, "kind": kind, "passed": True,
                  "checks": ["kyc_status", "sanctions_list", "pep_screening"],
                  "ts": int(time.time())}
        if kind == "transaction" and (payload or {}).get("amount", 0) > 1000000:
            result["passed"] = False
            result["reason"] = "amount exceeds screening threshold"
        self.audit_log("compliance_check", {"kind": kind, "passed": result["passed"]},
                       tenant=tenant_id)
        return result

    def reconcile(self, tenant_id, account, expected, actual):
        diff = round(float(actual) - float(expected), 6)
        rec = {"id": "rec_" + uuid.uuid4().hex[:12], "tenant": tenant_id,
               "account": account, "expected": float(expected),
               "actual": float(actual), "diff": diff,
               "status": "matched" if diff == 0 else "mismatch",
               "ts": int(time.time())}
        self.reconciliations[rec["id"]] = rec
        self.audit_log("reconciliation", {"account": account, "diff": diff},
                       tenant=tenant_id)
        return rec

    def audit_export(self, tenant=None, limit=1000):
        rows = list(self.audit)
        if tenant:
            rows = [r for r in rows if r.get("tenant") == tenant]
        return rows[-limit:]
